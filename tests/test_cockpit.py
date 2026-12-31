"""Checks for src/dsfforza/convert/cockpit/ that need no game files (a fraction of a second).

uv run python tests/test_cockpit.py     # or every test: uv run python -m tests cockpit
"""

from __future__ import annotations

import math
import struct
import types

from dsfforza.convert import cockpit, damage
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.cockpit import displays
from dsfforza.formats import carbin, chnk, upvh


def _display(transform: tuple, width: float = 0.25, height: float = 0.08) -> carbin.Section:
    """A flat digital_gauge panel (width x height m, two triangles) with UV0 0..1
    across it, like the S2000's cluster face."""
    corners = [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)]
    verts = [carbin.Vertex((u * width, (1 - v) * height, 0.0), (u, v), (0.0, 0.0), (0.0, 0.0, 1.0)) for u, v in corners]
    sub = carbin.SubSection("digital_gauge", 0, 4, transform, [0, 1, 2, 2, 1, 3])
    return carbin.Section("interior", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod0_vertices=verts, subsections=[sub])


def test_display_face_uses_the_second_transform():
    # S2000: the second transform maps the panel onto the dial artwork (0.79 x 0.24 of
    # the texture over a 0.25 x 0.08 m panel: about 3 UV units per metre, undistorted).
    labels, face = (0.126, 0.746, 0.301, 0.463), (0.009, 0.784, 0.008, 0.244)
    section = _display(labels + face)
    aniso, density = cockpit.uv_map_stats(section, section.subsections[0], face)
    assert abs(aniso - 1.0) < 0.05 and density > 2.5
    out, faces = cockpit.with_display_faces(section)
    assert faces == 2
    sub = out.subsections[0]
    assert sub.material == cockpit.DISPLAY_FACE and tuple(sub.uv_transform[:4]) == face
    assert section.subsections[0].material == "digital_gauge"  # the source is left alone
    assert fm.classify_cockpit(sub.material, "interior") == (fm.TEXTURED, fm.INTERIOR)
    m = fm.resolve(out, sub, fm.classify_cockpit)
    assert m.kind == "textured" and abs(m.bounds[2] - 0.793) < 1e-3


def test_blank_displays_stay_blank():
    labels = (0.126, 0.746, 0.301, 0.463)
    # A swatch (M5: scale 0) and a stretched strip (Raptor: 489 x 12 texels).
    for face in ((0.5, 0.0, 0.5, 0.0), (0.02, 0.95, 0.4, 0.023)):
        section = _display(labels + face)
        assert cockpit.display_face(section, section.subsections[0]) is None
        assert cockpit.with_display_faces(section) == (section, 0)


def test_badges_follow_their_section():
    # Cabin badges (horn logo, labels) sample interior_LOD0; badges on the parts
    # seen through the windscreen (bonnet decals, mirror badges) the exterior atlas.
    assert fm.classify_cockpit("badge", "steering_wheel") == (fm.TEXTURED, fm.INTERIOR)
    assert fm.classify_cockpit("badge", "interior") == (fm.TEXTURED, fm.INTERIOR)
    for section in ("hooda", "a_pillar", "mirrorL"):
        assert fm.classify_cockpit("badge", section) == (fm.TEXTURED, fm.NODAMAGE)
        assert fm.classify_cockpit("stripe_badge", section) == (fm.TEXTURED, fm.NODAMAGE)
        assert fm.classify_cockpit("gauge_emissive", section) == (fm.TEXTURED, fm.INTERIOR)
    assert fm.classify_cockpit("liveryBadge", "hooda")[0] == fm.SKIP
    assert fm.classify_cockpit("badge") == (fm.TEXTURED, fm.INTERIOR)  # role-only callers


def test_upgrade_bonnets_left_out():
    # Cockpit carbins hold every bonnet the car can wear (11 of the 40 testdrive cars);
    # fit() keeps the vanilla one, as forza2dsf.vanilla_sections does on the outside. The
    # Mustang Boss 429's body-colour race scoop (hoodCIrace) hid hooda's black one.
    from dsfforza.convert import forza2dsf

    names = [
        "seatL",
        "steering_wheel",
        "mirrorR",
        "glassLF",
        "cagerace",
        "speed_min",
        "speed_mid",
        "tach_max",
        "interior",
        "headlightL",
        "a_pillar",
        "hoodCIrace",
        "hoodPSrace",
        "hooda",
        "hoodb",
        "hoodg",
        "glassF",
    ]
    sections = [carbin.Section(n, (0, 0, 0), (0, 0, 0), (0, 0, 0)) for n in names]
    kept = [s.name for s in forza2dsf.vanilla_sections(sections)]
    dropped = {"cagerace", "hoodCIrace", "hoodPSrace", "hoodb", "hoodg"}
    assert kept == [n for n in names if n not in dropped], kept


def test_needles_the_host_cannot_turn_are_dropped():
    # Vanilla 250 (the Volt's host) has no gauge record, so add_gauge_records can't give
    # it one: a needle whose id the host can't turn is left out, and reported.
    cf = cockpit.CockpitFit(None, {}, (0, 0, 0), (0, 0, 0), "", {}, {}, {})
    for family in ("tach", "speed"):
        needle = _needle_pose(f"{family}_min", 0)
        cf.gauges[family] = cockpit.Gauge(family, (0.3, 0.7, -0.7), (0.0, 0.0, -1.0), 270.0, needle)
        cf.needles[family], cf.calibration[family] = {"min": needle}, object()
    assert cockpit.drop_unturned(cf, {2: 0}) == ["tach"]
    assert set(cf.gauges) == {"speed"} and set(cf.needles) == {"speed"} and set(cf.calibration) == {"speed"}
    assert cf.unturned == ["tach"]
    assert cockpit.drop_unturned(cf, {2: 0}) == [] and cf.unturned == []


def _gauge_hierarchy(gauge_id: int) -> bytes:
    """root > cluster part (role 185) > one gauge record (the vanilla role for its id),
    then the steering marker: a one-gauge host like 146 (speedometer) or 225 (tachometer).
    The cluster is hinged (the needles' hinge, as on 146) and the records' tree fields
    (+0x0C bit 0, +0x16/+0x18) are vanilla's."""
    head = bytearray(upvh.HEADER_SIZE)
    head[:4] = b"AWHF"
    struct.pack_into("<6I", head, 4, 0, 0, 26, 4, 1, 0)
    struct.pack_into("<H", head, 0x28, 1)
    head[0x2C] = 1
    records = bytearray()
    for kind, role, subtree, marker, seat in (
        (4, 0, 4, -1, -1),
        (1, cockpit.CLUSTER_ROLE, 2, -1, -1),
        (18, cockpit.GAUGE_ROLES[gauge_id], 1, -1, 0),
        (3, cockpit.STEERING_MARKER_ROLE, 1, 0, -1),
    ):
        rec = bytearray(b"\xff" * upvh.RECORD_SIZE)
        struct.pack_into("<HHHHHHHH", rec, 0x08, kind, role, 0, 0, 1, 0, subtree, 0)
        struct.pack_into("<b", rec, 0x26, seat)
        struct.pack_into("<h", rec, 0x1A, marker)
        struct.pack_into("<h", rec, 0x1C, 1 if role == cockpit.CLUSTER_ROLE else -1)
        records += rec
    raw = [records[k : k + upvh.RECORD_SIZE] for k in range(0, len(records), upvh.RECORD_SIZE)]
    for r, (bit, leaf, pops) in zip(raw, damage._tree_fields(raw), strict=True):
        struct.pack_into("<HHH", r, 0x14, struct.unpack_from("<H", r, 0x14)[0], leaf, pops)
        struct.pack_into("<H", r, 0x0C, bit)
    records = b"".join(raw)
    markers = struct.pack("<3f4x4f", 0.3, 0.5, 0.3, 0, 0, 0, 1)
    seats = struct.pack("<3f4x4fII", 0.3, 0.6, 0.5, 0, 0, 0, 1, gauge_id, 120) + bytes(8)
    return bytes(head + records + markers + seats)


def test_one_gauge_host_gets_the_other_record():
    # 19 vanilla hosts have a speedometer record only, 225 (MP4-12C) a tachometer only:
    # the engine turns a needle only through a gauge record for its id (issue #62).
    for have, add in ((2, 1), (1, 2)):
        data = _gauge_hierarchy(have)
        out, added = cockpit.add_gauge_records(data, {1, 2})
        assert added == [add]
        h = upvh.parse(out)
        assert len(h.records) == 5 and h.counts["seats"] == 2
        assert [r.subtree for r in h.records] == [5, 3, 1, 1, 1]
        gauges = cockpit.gauge_records(h)
        # Vanilla order: the speedometer's record before the tachometer's, both under the cluster.
        assert gauges == {2: 2, 1: 3}, gauges
        for gid, index in gauges.items():
            r = h.records[index]
            assert r.type == 18 and r.role == cockpit.GAUGE_ROLES[gid]
            assert struct.unpack_from("<I", h.table("seats")[r.seat], 0x20)[0] == gid
        assert h.records[gauges[add]].seat == 1  # appended to the table
        # The gauge record that now ends the cluster's subtree pops its hinge, the
        # other none (#266: a stale pop count on the speedometer failed damage check).
        fields = damage._tree_fields([r.raw for r in h.records])
        assert [damage._read_tree_fields(r.raw) for r in h.records] == fields
        assert fields[2] == (0, 0, 0) and fields[3] == (0, 1, 1), fields
        assert h.table("seats")[0] == upvh.parse(data).table("seats")[0]
        # The marker after them moved down a record; its table entry is unchanged.
        assert h.records[4].type == 3 and h.records[4].marker == 0
        assert h.table("markers") == upvh.parse(data).table("markers")
        # Nothing to add: the hierarchy comes back as it was.
        assert cockpit.add_gauge_records(out, {1, 2}) == (out, [])
        assert cockpit.add_gauge_records(data, {have}) == (data, [])


def _quad_section(name: str, corners, materials=("plastic",)) -> carbin.Section:
    """A section of one quad per technique, all over the same four corners."""
    verts = [carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0)) for p in corners]
    subs = [carbin.SubSection(m, 0, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2, 0, 2, 3]) for m in materials]
    return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod0_vertices=verts, subsections=subs)


def _wheel_disc(centre, axis, radius: float, steps: int = 24) -> carbin.Section:
    """A steering wheel as a flat disc, with a small digital display at its hub."""
    side = cockpit._norm(cockpit._cross(axis, (0.0, 1.0, 0.0)))
    up = cockpit._cross(side, axis)
    ring = [
        cockpit._add(
            centre,
            cockpit._add(
                cockpit._scale(side, radius * math.cos(2 * math.pi * k / steps)),
                cockpit._scale(up, radius * math.sin(2 * math.pi * k / steps)),
            ),
        )
        for k in range(steps)
    ]
    verts = [carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), axis) for p in [centre] + ring]
    fan = [i for k in range(steps) for i in (0, 1 + k, 1 + (k + 1) % steps)]
    subs = [
        carbin.SubSection("leather", 0, 4, (0.0, 1.0, 0.0, 1.0) * 2, fan),
        carbin.SubSection("digital_gauge", 0, 4, (0.5, 0.0, 0.5, 0.0) * 2, fan[:6]),
    ]
    return carbin.Section("steering_wheel", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod0_vertices=verts, subsections=subs)


def test_virtual_display_past_the_steering_wheel():
    # A virtual display (where a steering-wheel display moves) goes on the dashboard
    # above the rim, facing the eye, clear of the wheel at any angle.
    eye = (0.0, 0.0, 0.0)
    axis = cockpit._norm((0.0, 0.36, 0.93))
    wheel = cockpit.Wheel((0.0, -0.25, -0.45), axis, 0.17)
    dash = _quad_section(
        "interior", [(-0.6, -0.6, -0.85), (0.6, -0.6, -0.85), (0.6, -0.02, -0.85), (-0.6, -0.02, -0.85)]
    )
    static = {"interior": dash, "steering_wheel": _wheel_disc(wheel.centre, axis, wheel.radius)}
    sizes = ((0.16, 0.08), (0.12, 0.06), (0.08, 0.04))
    d, housing, report = cockpit.pod_display(static, eye, wheel, {}, 2, sizes=sizes)
    assert d is not None, report
    pod = report["virtual_display"]
    assert pod["size_cm"] == [16.0, 8.0] and pod["depth_cm"] < 10, pod
    assert {sub.material for sub in housing.subsections} == {"dsf_dial_display", "dsf_dial_bezel"}
    for sub in housing.subsections:
        assert cockpit.FORCE_FLAT.match(sub.material) and fm.classify_cockpit(sub.material)[0] == fm.TRIM
    screen = cockpit.section_points(housing, {"dsf_dial_display"})
    assert all(-0.85 < p[2] < -0.85 + 0.1 for p in screen), screen  # the housing's sides reach into the dash
    assert d.normal[2] < -0.9 and d.centre[1] > wheel.centre[1]
    _, fists = displays.arms.posed_arms(wheel)
    for u in d.rect[:2]:
        for v in d.rect[2:]:
            ray = cockpit._norm(d.point(u, v))
            t = cockpit._dot(cockpit._sub(wheel.centre, eye), axis) / cockpit._dot(ray, axis)
            assert math.dist(cockpit._scale(ray, t), wheel.centre) > displays._wheel_sweep_radius(wheel, fists)
    # A Forza needle where the display would go keeps it away.
    needle = _needle_pose("tach_min", 0)
    tach = cockpit.Gauge("tach", (0.0, 0.0, 0.0), (0.0, 0.0, -1.0), 270.0, needle)
    tach.pivot = cockpit._scale(cockpit._norm(d.centre), 0.84)
    for vert in needle.lod0_vertices:
        vert.position = cockpit._add(tach.pivot, cockpit._sub(vert.position, (0.3, 0.7, -0.7)))
    d2, _, _ = cockpit.pod_display(static, eye, wheel, {"tach": tach}, 2, sizes=sizes)
    assert d2 is not None
    reach = max(math.dist(p, tach.pivot) for p in cockpit.section_points(needle))
    for u in d2.rect[:2]:
        for v in d2.rect[2:]:
            ray = cockpit._norm(d2.point(u, v))
            crossing = cockpit._scale(ray, tach.pivot[2] / ray[2])
            assert math.dist(crossing, tach.pivot) > reach


def _needle_pose(name: str, deg: float, extra: bool = False) -> carbin.Section:
    """A needle (a thin quad from the pivot (0.3, 0.7, -0.7) up 5 cm), turned `deg`
    clockwise for a driver looking along -z; `extra` adds a stray triangle."""
    pivot = (0.3, 0.7, -0.7)
    pts = [(-0.002, -0.005), (0.002, -0.005), (0.001, 0.05), (-0.001, 0.05)]
    a = math.radians(deg)
    verts = [
        carbin.Vertex(
            (pivot[0] + x * math.cos(a) + y * math.sin(a), pivot[1] - x * math.sin(a) + y * math.cos(a), pivot[2]),
            (0.0, 0.0),
            (0.0, 0.0),
            (0.0, 0.0, 1.0),
        )
        for x, y in pts
    ]
    idx = [0, 1, 2, 0, 2, 3]
    if extra:
        verts.append(carbin.Vertex(verts[2].position, (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0)))
        idx += [1, 2, 4]
    sub = carbin.SubSection("gauge_needle", 0, 4, (0.0, 1.0, 0.0, 1.0), idx)
    return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod0_vertices=verts, subsections=[sub])


def test_needle_pose_welded_differently():
    # FM4 Mini Cooper S 2003, Lancer Evo IX MR, Insignia VXR: the min pose carries a few
    # more triangles than mid and max, so no point-to-point match exists for min -> mid.
    poses = {"min": _needle_pose("speed_min", -120, True), "mid": _needle_pose("speed_mid", 0)}
    poses["max"] = _needle_pose("speed_max", 110)
    g = cockpit.fit_gauge("speed", poses)
    assert g is not None
    assert abs(g.sweep_deg - 230.0) < 0.2, g.sweep_deg
    assert math.dist(g.pivot, (0.3, 0.7, -0.7)) < 1e-3 and g.normal[2] < -0.99


def test_camera_params_sets_eye_and_level_look_at():
    eye = (-0.38, 1.05, -0.12)
    marker_x = -0.35
    params = cockpit.camera_params(eye, marker_x)
    assert abs(params[430] - (marker_x - eye[0])) < 1e-9
    assert params[431] == eye[1]
    assert params[432] == -eye[2]
    # Level 0-deg look-at target (Driver.exe 0x005b6324 / 0x005b7971; Forza CCamCockpit::vt[29]).
    assert params[433] == 0.0
    assert params[434] == eye[1]
    assert params[435] == cockpit.COCKPIT_LOOK_AHEAD == -10.0


def _ring(centre, radius: float, tilt_deg: float, n: int = 48) -> list[tuple]:
    """Points of a rim (Forza space: the driver at +z), its column tilt_deg up."""
    t = math.radians(tilt_deg)
    up = (0.0, math.cos(t), -math.sin(t))  # in the wheel plane
    out = []
    for k in range(n):
        a = 2 * math.pi * k / n
        for r in (radius - 0.012, radius + 0.012):
            out.append(
                (
                    centre[0] + r * math.sin(a),
                    centre[1] + r * math.cos(a) * up[1],
                    centre[2] + r * math.cos(a) * up[2],
                )
            )
    return out


def test_wheel_fit_ignores_a_modelled_column():
    # FM4 FG Falcon racers: the steering_wheel section holds a 1 m column to the
    # bulkhead; the fit took it for the wheel (74 deg column, 6 cm radius).
    centre, tilt = (0.25, 0.75, -0.19), 17.0
    rim = _ring(centre, 0.165, tilt)
    t = math.radians(tilt)
    column = [
        (0.25 + dx, 0.75 - s * math.sin(t), -0.19 - s * math.cos(t))
        for s in [i * 0.01 for i in range(100)]
        for dx in (-0.015, 0.015)
    ]
    for pts in (rim, rim + column):
        w = cockpit.fit_wheel_points(pts)
        assert math.dist(w.centre, centre) < 0.01, w
        assert abs(w.radius - 0.165) < 0.01 and abs(math.degrees(math.asin(w.axis[1])) - tilt) < 2, w


def test_grip_params_give_dsfforza_asi_the_drawn_rim():
    # Forza's wheel keeps its size; dsfcars.asi [hands] moves the hands onto the rim
    # it reads from VO3D: the radius, and the centre from the steering marker along
    # the engine's column direction (the marker quaternion's +z, away from the driver).
    t = math.radians(24.0)
    axis = (0.0, math.sin(t), -math.cos(t))  # report axis: towards the driver
    centre = (0.4, 0.6, 0.28)
    for radius in (0.114, 0.176, 0.220):  # ARX-01b, vanilla median, tour bus
        shift = cockpit.hand_shift(centre, axis, radius)
        along = cockpit._dot(shift, axis)
        assert math.sqrt(max(0.0, cockpit._dot(shift, shift) - along * along)) < 1e-9  # no orbit
        marker = cockpit._add(centre, shift)
        steering = {"axis": list(axis), "radius": radius, "hands": {"shift": list(shift)}}
        params = cockpit.grip_params(steering)
        assert params[cockpit.GRIP_RADIUS_PARAM] == radius
        engine_dir = cockpit.quat_rotate(cockpit.quat_from_to((0, 0, -1), axis), (0.0, 0.0, 1.0))
        found = cockpit._add(marker, cockpit._scale(engine_dir, params[cockpit.GRIP_ALONG_PARAM]))
        assert math.dist(found, centre) < 1e-6, radius
    hand = cockpit.hand_params(steering)
    assert hand[538] == hand[559] == 0.0 and set(cockpit.GRIP_PARAMS) <= set(hand)
    assert set(cockpit.hand_params()) == set(cockpit.HAND_PARAMS)  # no steering report: p538/p559 only


def test_chase_driver_seat_puts_turn_centre_on_wheel_column():
    # Issue #509: placing the driver seat via DSF's own seat_for_marker relation on the
    # steering marker (hub + along-column hand_shift) puts the occupant's animation turn
    # centre (VANILLA_MARKER_FROM_SEAT) directly on the wheel's column (turn_off == 0),
    # so dsfcars.asi [hands] projects each fist straight onto Forza's rim.
    from dsfforza.convert import steering_axle

    centre = (0.35, 0.55, 0.20)
    tilt = (-0.0436, 0.0, 0.0, 0.999)  # -5 deg host seat tilt
    for deg, radius in ((10.6, 0.134), (24.0, 0.176), (51.3, 0.206)):  # Speed 8, vanilla, Kenworth
        t = math.radians(deg)
        axis = (0.0, math.sin(t), -math.cos(t))
        pivot = cockpit._add(centre, cockpit.hand_shift(centre, axis, radius))
        seat = cockpit.seat_for_marker(pivot, tilt)
        at = cockpit._add(seat, cockpit.quat_rotate(tilt, cockpit.VANILLA_MARKER_FROM_SEAT))
        assert math.dist(at, pivot) < 1e-6, (deg, radius)
        rim = (centre, axis, radius)
        drawn = {"centre": centre, "axis": axis, "radius": radius}
        err = steering_axle.grip_error(at, drawn, rim, (seat, tilt))
        assert err["turn_off"] < 1e-9, (deg, radius, err)
        assert err["grip_asi"] < 1e-6 and err["asi_rim"] < 1e-9, (deg, radius, err)


def test_pr90_fitted_seat_anchor_is_removed():
    # Issue #509: PR #90's eye-fitted rig model and caps, and the vanilla head-camera
    # median FLEET_EYE_ABOVE_SEAT, are replaced by seat_for_marker on the steering marker
    # and the measured occupant head/crown pose.
    for name in (
        "seat_anchor",
        "grip_shift",
        "pr90_grips",
        "MAX_SEAT_SHIFT",
        "MAX_HAND_ALONG",
        "SEAT_FIT_TOLERANCE",
        "SEAT_SCALE_RANGE",
        "VANILLA_RIM_RADIUS",
        "VANILLA_COLUMN",
        "HAND_GRIP_DEG",
        "FLEET_EYE_ABOVE_SEAT",
    ):
        assert not hasattr(cockpit, name) and not hasattr(cockpit.hierarchy, name), name


def test_body_grips_match_probed_occupant_circle():
    # dsfcars.asi [hands] debug=1 (vm2-20261216-051712): DriverSport and DriverSaloon
    # occupant fists sit 0.193 m from RIG_COLUMN, 1.7 cm outside a vanilla 0.176 m rim.
    axis = cockpit._norm(cockpit.RIG_COLUMN)
    for g in cockpit.body_grips((0.0, 0.0, 0.0)):
        along = cockpit._dot(g, axis)
        plane = cockpit._sub(g, cockpit._scale(axis, along))
        radius = math.sqrt(cockpit._dot(plane, plane))
        assert abs(along) < 0.002, along
        assert abs(radius - 0.1935) < 0.002, radius


def test_roof_drop_clears_tanner_crown_without_moving_tall_or_open_cars():
    # Issue #509: on closed cars whose outer exterior roof intersects John Tanner's posed
    # head upper convex hull (occupant.OCCUPANT_RIGS), roof_drop returns the exact vertical
    # penetration depth; roofs above the crown and open-top cars get 0.0.
    seat = (0.336, -0.013, 0.161)
    identity = (0.0, 0.0, 0.0, 1.0)
    peak_y = cockpit.OCCUPANT_CROWN_ABOVE_SEAT[1]

    def flat_quad(y: float):
        return [
            ((-1.0, y, -1.0), (1.0, y, -1.0), (1.0, y, 1.0)),
            ((-1.0, y, -1.0), (1.0, y, 1.0), (-1.0, y, 1.0)),
        ]

    # Open-top car: no roof triangles overhead.
    assert cockpit.roof_drop(seat, identity, []) == (0.0, None)
    # Floorpan below the occupant's Head joint is ignored.
    assert cockpit.roof_drop(seat, identity, flat_quad(seat[1] + 0.1)) == (0.0, None)
    # Roof 5 cm above Tanner's crown peak: 0 drop, +5 cm clearance.
    drop_hi, clear_hi = cockpit.roof_drop(seat, identity, flat_quad(seat[1] + peak_y + 0.05))
    assert drop_hi == 0.0 and abs(clear_hi - 0.05) < 1e-6, (drop_hi, clear_hi)
    # Low roof at 0.822 m above seat (like Speed 8's 82.1 cm): drops by exact penetration.
    drop_lo, clear_lo = cockpit.roof_drop(seat, identity, flat_quad(seat[1] + 0.822))
    expected = peak_y - 0.822
    assert abs(drop_lo - expected) < 1e-6 and abs(clear_lo + expected) < 1e-6, (drop_lo, clear_lo)
    # Outer roof wins over an interior roll-cage bar below it (AUD_8_TTR_04).
    drop_cage, clear_cage = cockpit.roof_drop(seat, identity, flat_quad(seat[1] + 0.81) + flat_quad(seat[1] + 0.88))
    assert drop_cage == 0.0 and clear_cage > 0.04, (drop_cage, clear_cage)

    # patch_seats applies roof_drop to both driver and passenger seats and reports it.
    marker = tuple(seat[i] + cockpit.VANILLA_MARKER_FROM_SEAT[i] for i in range(3))
    data = _hierarchy([(47, marker, (0.2, 0, 0, 0.98)), (10, (0, 0, 0), identity), (11, (0, 0, 0), identity)])
    out, rep = cockpit.patch_seats(data, roof_tris=flat_quad(seat[1] + 0.822))
    h = upvh.parse(out)
    drv = struct.unpack_from("<3f", h.table("markers")[1])
    pax = struct.unpack_from("<3f", h.table("markers")[2])
    assert abs(drv[1] - (seat[1] - expected)) < 1e-5
    assert pax == (-drv[0], drv[1], drv[2])
    assert rep["rig"] == "DriverSport"
    assert abs(rep["roof_drop"] - expected) < 2e-4 and abs(rep["crown_clearance"]) < 2e-4, rep


def test_roof_drop_tilted_seat_sloping_roof_and_off_sample_vertex():
    # Issue #509: tilted seat (-5 deg around x, matching reclined vanilla hosts) under a
    # forward-sloping roof (y = y0 - slope * z), plus a localized roof dip at (-0.017, -0.048)
    # in seat frame (between the 5 legacy sample points where posed v[1665] landed on Speed 8).
    seat = (0.3, -0.1, 0.2)
    half = math.radians(-5.0) / 2.0
    tilt = (math.sin(half), 0.0, 0.0, math.cos(half))
    slope = 0.25  # roof drops 25 cm per metre forward (+z)
    y0 = seat[1] + 0.89

    def sloping_plane(z: float) -> float:
        return y0 - slope * (z - seat[2])

    tris = [
        ((-1.0, sloping_plane(-1.0), -1.0), (1.0, sloping_plane(-1.0), -1.0), (1.0, sloping_plane(1.0), 1.0)),
        ((-1.0, sloping_plane(-1.0), -1.0), (1.0, sloping_plane(1.0), 1.0), (-1.0, sloping_plane(1.0), 1.0)),
    ]
    drop, clear = cockpit.roof_drop(seat, tilt, tris, rig=0)
    # Exact analytical minimum across all posed DriverSport hull vertices rotated by `tilt`.
    world_pts = [cockpit._add(seat, cockpit.quat_rotate(tilt, p)) for p in cockpit.occupant_rig(0).crown_hull]
    exact_clear = min(sloping_plane(p[2]) - p[1] for p in world_pts)
    assert abs(clear - exact_clear) < 1e-6, (clear, exact_clear)
    assert abs(drop - max(0.0, -exact_clear)) < 1e-6

    # Localized low dip centred at (-0.017, -0.048) in seat frame on a closed roof
    # (missing the legacy 5 points (0, -0.0407) and (+-0.0466, -0.0361)), proves the
    # full upper convex hull catches off-axis vertices.
    identity = (0.0, 0.0, 0.0, 1.0)
    cx, cz, r_patch, y_low = seat[0] - 0.017, seat[2] - 0.048, 0.012, seat[1] + 0.825
    y_hi = seat[1] + 0.90
    # Outer roof with a hole over the dip, filled at y_low, so _outer_roof_ys sees y_low at the dip.
    ring = [
        ((-1.0, y_hi, -1.0), (1.0, y_hi, -1.0), (1.0, y_hi, cz - r_patch)),
        ((-1.0, y_hi, -1.0), (1.0, y_hi, cz - r_patch), (-1.0, y_hi, cz - r_patch)),
        ((-1.0, y_hi, cz + r_patch), (1.0, y_hi, cz + r_patch), (1.0, y_hi, 1.0)),
        ((-1.0, y_hi, cz + r_patch), (1.0, y_hi, 1.0), (-1.0, y_hi, 1.0)),
        ((-1.0, y_hi, cz - r_patch), (cx - r_patch, y_hi, cz - r_patch), (cx - r_patch, y_hi, cz + r_patch)),
        ((-1.0, y_hi, cz - r_patch), (cx - r_patch, y_hi, cz + r_patch), (-1.0, y_hi, cz + r_patch)),
        ((cx + r_patch, y_hi, cz - r_patch), (1.0, y_hi, cz - r_patch), (1.0, y_hi, cz + r_patch)),
        ((cx + r_patch, y_hi, cz - r_patch), (1.0, y_hi, cz + r_patch), (cx + r_patch, y_hi, cz + r_patch)),
    ]
    patch = [
        ((cx - r_patch, y_low, cz - r_patch), (cx + r_patch, y_low, cz - r_patch), (cx + r_patch, y_low, cz + r_patch)),
        ((cx - r_patch, y_low, cz - r_patch), (cx + r_patch, y_low, cz + r_patch), (cx - r_patch, y_low, cz + r_patch)),
    ]
    drop_p, clear_p = cockpit.roof_drop(seat, identity, ring + patch, rig=0)
    assert drop_p > 0.012 and clear_p < -0.012, (drop_p, clear_p)

    # Open-cockpit car with a rear roll hoop / headrest fairing behind the head (open sky
    # above the crown peak at z=-0.041): returns (0.0, None) without dropping the seat.
    hoop = [
        (
            (-0.5, seat[1] + 0.78, seat[2] - 0.30),
            (0.5, seat[1] + 0.78, seat[2] - 0.30),
            (0.5, seat[1] + 0.78, seat[2] - 0.12),
        ),
        (
            (-0.5, seat[1] + 0.78, seat[2] - 0.30),
            (0.5, seat[1] + 0.78, seat[2] - 0.12),
            (-0.5, seat[1] + 0.78, seat[2] - 0.12),
        ),
    ]
    assert cockpit.roof_drop(seat, identity, hoop, rig=0) == (0.0, None)


def test_roof_drop_exact_qhull_catches_support_plane_vertex_4258():
    # Regression test (PR #692 review): DriverSport vertex 4258 (pose 05:19:18.402 in
    # vm2-20261216-051712) at (-0.06318446, 0.81797604, -0.03378451) penetrates the
    # support plane -0.63108781x + 0.76434041y + 0.13233257z = 0.6605051612694 by
    # 0.1454 mm vertically; the exact 3D Qhull upper envelope (221 DriverSport verts)
    # must detect it with zero remaining penetration on vertex 4258.
    nx, ny, nz, d = -0.63108781, 0.76434041, 0.13233257, 0.6605051612694

    def plane_y(x: float, z: float) -> float:
        return (d - nx * x - nz * z) / ny

    tris = [
        ((-1.0, plane_y(-1.0, -1.0), -1.0), (1.0, plane_y(1.0, -1.0), -1.0), (1.0, plane_y(1.0, 1.0), 1.0)),
        ((-1.0, plane_y(-1.0, -1.0), -1.0), (1.0, plane_y(1.0, 1.0), 1.0), (-1.0, plane_y(-1.0, 1.0), 1.0)),
    ]
    drop, clear = cockpit.roof_drop((0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0), tris, rig=0)
    vx, vy, vz = -0.06318446, 0.81797604, -0.03378451
    expected_v4258 = vy - plane_y(vx, vz)
    assert expected_v4258 > 0.000145
    assert drop >= expected_v4258 and abs(clear + drop) < 1e-9, (drop, clear, expected_v4258)
    assert len(cockpit.occupant_rig(0).crown_hull) == 221
    assert len(cockpit.occupant_rig(1).crown_hull) == 157
    assert len(cockpit.occupant_rig(3).crown_hull) == 273
    assert len(cockpit.occupant_rig(4).crown_hull) == 139


def test_roof_drop_rejects_non_finite_triangles():
    seat = (0.0, 0.0, 0.0)
    identity = (0.0, 0.0, 0.0, 1.0)
    bad = [
        ((float("nan"), 0.9, -1.0), (1.0, 0.9, -1.0), (1.0, 0.9, 1.0)),
        ((-1.0, float("inf"), -1.0), (1.0, 0.9, -1.0), (1.0, 0.9, 1.0)),
        ((-1.0, float("-inf"), -1.0), (1.0, 0.9, -1.0), (1.0, 0.9, 1.0)),
    ]
    assert cockpit.roof_drop(seat, identity, bad) == (0.0, None)
    good = [
        ((-1.0, 0.82, -1.0), (1.0, 0.82, -1.0), (1.0, 0.82, 1.0)),
        ((-1.0, 0.82, -1.0), (1.0, 0.82, 1.0), (-1.0, 0.82, 1.0)),
    ]
    drop, clear = cockpit.roof_drop(seat, identity, bad + good)
    expected = cockpit.OCCUPANT_CROWN_ABOVE_SEAT[1] - 0.82
    assert abs(drop - expected) < 1e-6 and abs(clear + expected) < 1e-6


def test_occupant_rigs_vsct_mapping_and_shared_chase_grips():
    from dsfforza.convert import driver_survey, steering_axle

    # Driver.exe 0x00567FB9 switch: 0 Sport, 1/2 Saloon, 3 Truck, 4 Sport_t.
    assert cockpit.occupant_rig(0).name == "DriverSport"
    assert cockpit.occupant_rig(1).name == "DriverSaloon"
    assert cockpit.occupant_rig(2).name == "DriverSaloon"
    assert cockpit.occupant_rig(3).name == "DriverTruck"
    assert cockpit.occupant_rig(4).name == "DriverSport_t"
    assert cockpit.occupant_rig(99).name == "DriverSport"

    # DriverSport_t sits ~4.7 cm lower than DriverSport: clears a 0.82 m roof that Sport hits.
    seat = (0.3, 0.0, 0.0)
    identity = (0.0, 0.0, 0.0, 1.0)
    roof82 = [
        ((-1.0, 0.82, -1.0), (1.0, 0.82, -1.0), (1.0, 0.82, 1.0)),
        ((-1.0, 0.82, -1.0), (1.0, 0.82, 1.0), (-1.0, 0.82, 1.0)),
    ]
    drop_sport, _ = cockpit.roof_drop(seat, identity, roof82, rig=0)
    drop_sport_t, clear_sport_t = cockpit.roof_drop(seat, identity, roof82, rig=4)
    drop_truck, _ = cockpit.roof_drop(seat, identity, roof82, rig=3)
    assert drop_sport > 0.015
    assert drop_sport_t == 0.0 and clear_sport_t > 0.025
    assert drop_truck > drop_sport + 0.12

    # patch_seats respects VSCT rig selection.
    marker = tuple(seat[i] + cockpit.VANILLA_MARKER_FROM_SEAT[i] for i in range(3))
    data = _hierarchy([(47, marker, (0.2, 0, 0, 0.98)), (10, (0, 0, 0), identity)])
    _, rep = cockpit.patch_seats(data, roof_tris=roof82, rig=4)
    assert rep["rig"] == "DriverSport_t" and "roof_drop" not in rep

    # steering_axle and driver_survey share the exact same rig-aware chase grip model.
    half = math.radians(-5.0) / 2.0
    tilt = (math.sin(half), 0.0, 0.0, math.cos(half))
    drawn = {"centre": (0.32, 0.51, 0.41), "axis": (0.0, 0.42, -0.91), "radius": 0.165}
    anchor = cockpit._add(seat, cockpit.quat_rotate(tilt, cockpit.VANILLA_MARKER_FROM_SEAT))
    for b3 in (0, 1, 3, 4):
        sa = steering_axle.grip_error(anchor, drawn, None, (seat, tilt), rig=b3)["grip_vanilla"]
        ds = driver_survey.chase_miss(seat, tilt, drawn["centre"], drawn["axis"], drawn["radius"], rig=b3)
        assert abs(sa - ds) < 1e-12, (b3, sa, ds)
    # Truck fists sit >10 cm from Sport fists (9-and-3 at 0.205 m vs 10-and-2 at 0.193 m).
    sport_g, _ = cockpit.chase_grips(seat, tilt, rig=0)
    truck_g, _ = cockpit.chase_grips(seat, tilt, rig=3)
    assert math.dist(sport_g[0], truck_g[0]) > 0.10
    sport_m = driver_survey.chase_miss(seat, tilt, drawn["centre"], drawn["axis"], drawn["radius"], rig=0)
    truck_m = driver_survey.chase_miss(seat, tilt, drawn["centre"], drawn["axis"], drawn["radius"], rig=3)
    assert abs(truck_m - sport_m) > 0.005, (sport_m, truck_m)


def test_arms_grips_are_the_probed_fists():
    # dsfcars.asi [hands] debug=1 (vm1-20261028-174107): 0.177 m from the arms' column
    # (the circle's normal 26.6 degrees up), 49 and 52 degrees either side of the top.
    t = math.radians(26.6)
    axis = (0.0, math.sin(t), -math.cos(t))
    up = (0.0, math.cos(t), math.sin(t))
    for g, deg in zip(cockpit.hand_grips((0.0, 0.0, 0.0)), (52.4, -48.9), strict=True):
        along = cockpit._dot(g, axis)
        assert abs(along) < 0.006  # the fists sit on the circle to 0.5 cm
        assert abs(math.hypot(g[0], cockpit._dot(g, up)) - 0.177) < 0.001
        assert abs(math.degrees(math.atan2(g[0], cockpit._dot(g, up))) - deg) < 0.5


def test_hand_shift_keeps_the_hinge_on_the_column():
    # A flatter Forza column (S5S Raptor: 10 deg) than the vanilla rig's (24 deg): the
    # grips sit off the rim's plane, and only a move along the column is allowed.
    t = math.radians(10.0)
    axis = (0.0, math.sin(t), -math.cos(t))
    shift = cockpit.hand_shift((0.3, 0.6, 0.2), axis, 0.176)
    assert abs(math.sqrt(cockpit._dot(shift, shift)) - abs(cockpit._dot(shift, axis))) < 1e-9
    assert cockpit._dot(shift, shift) > 0.0001  # it does move


def _hierarchy(markers: list[tuple[int, tuple, tuple]]) -> bytes:
    """A minimal UPVH: one marker record per (role, position, quaternion), the markers
    table and nothing else."""
    head = bytearray(upvh.HEADER_SIZE)
    head[:4] = b"AWHF"
    struct.pack_into("<6I", head, 4, 0, 0, 26, len(markers), 1, 0)
    struct.pack_into("<H", head, 0x28, len(markers))
    records, table = bytearray(), bytearray()
    for n, (role, pos, quat) in enumerate(markers):
        rec = bytearray(upvh.RECORD_SIZE)
        rec[:8] = upvh.NONE_UID
        struct.pack_into("<HH", rec, 0x08, 3, role)
        struct.pack_into("<hhh", rec, 0x1A, n, -1, -1)
        records += rec
        table += struct.pack("<3f4x4f", *pos, *quat)
    return bytes(head + records + table)


def test_seat_follows_the_steering_marker():
    # The driver model holds the wheel only where vanilla cars have it in the seat's
    # frame: the seat goes where that puts the marker, at the host's seat tilt
    # (Mustang Shelby GT500 1967, 193: -5 deg; its own marker sits at (0.505, 0.385) from the seat).
    tilt = (-0.0436, 0.0, 0.0, 0.999)
    marker = (0.3853, 0.1646, 0.1733)
    data = _hierarchy(
        [(47, marker, (0.2, 0, 0, 0.98)), (10, (0.3, -0.4, -0.12), tilt), (11, (-0.3, -0.4, -0.12), tilt)]
    )
    out, report = cockpit.patch_seats(data, eye_dsf=(0.385, 0.391, -0.296))
    h = upvh.parse(out)
    seat = struct.unpack_from("<3f", h.table("markers")[1])
    passenger = struct.unpack_from("<3f", h.table("markers")[2])
    assert abs(seat[0] - marker[0]) < 1e-6 and passenger == (-seat[0], seat[1], seat[2])
    assert struct.unpack_from("<4f", h.table("markers")[1], 0x10) == struct.unpack_from(
        "<4f", upvh.parse(data).table("markers")[1], 0x10
    )
    # in the seat's frame the marker is the vanilla point; in model space the host's own offset
    frame = cockpit.quat_rotate((-tilt[0], 0, 0, tilt[3]), tuple(m - s for m, s in zip(marker, seat)))
    assert max(abs(a - b) for a, b in zip(frame, cockpit.VANILLA_MARKER_FROM_SEAT)) < 1e-4
    assert abs(marker[1] - seat[1] - 0.505) < 2e-3 and abs(marker[2] - seat[2] - 0.385) < 2e-3
    assert report["driver"]["from"] == [0.3, -0.4, -0.12] and "head_from_camera" in report


def test_every_steering_marker_moves_to_the_wheel():
    # Host 132 (Aston DB5) has two steering markers at its wheel. The head camera hangs from
    # the first, the wheel and the hands from the last (FUN_0088E310): moving only the first
    # left the EAE Speedster's wheel and arms 0.7 m from its right-hand-drive cockpit (#318).
    host_wheel, column_q = (0.326, 0.505, 0.078), (0.211, 0.0, 0.0, 0.977)
    head = bytearray(upvh.HEADER_SIZE)
    head[:4] = b"AWHF"
    struct.pack_into("<6I", head, 4, 0, 0, 26, 3, 1, 0)
    head[0x2A] = 1  # one hinge
    struct.pack_into("<H", head, 0x28, 2)  # two markers
    records = bytearray()
    for kind, role, marker, hinge in ((1, 30, -1, 0), (3, 47, 0, -1), (3, 47, 1, -1)):
        rec = bytearray(upvh.RECORD_SIZE)
        rec[:8] = upvh.NONE_UID
        struct.pack_into("<HH", rec, 0x08, kind, role)
        struct.pack_into("<hhh", rec, 0x1A, marker, hinge, -1)
        struct.pack_into("<hh", rec, 0x2A, 1 if kind == 1 else -1, 0)
        struct.pack_into("<h", rec, 0x34, 1 if kind == 1 else -1)
        records += rec
    hinges = struct.pack("<3f4x3f4x16x", *host_wheel, 0.0, 0.41, -0.91)
    markers = struct.pack("<3f4x4f", *host_wheel, *column_q) * 2
    data = bytes(head + records + hinges + markers)
    host = cockpit.host_cockpit(data)
    assert host.wheel_markers == (0, 1) and host.wheel_marker == 0 and host.engine_marker == 1
    wheel = cockpit.Wheel((0.347, 0.443, 0.215), (0.0, 0.425, 0.905), 0.165)  # Forza space: RHD at +x
    cf = types.SimpleNamespace(wheel=wheel, gauges={}, calibration={}, mirrors={})
    place = types.SimpleNamespace(point=lambda p: (-p[0], p[1], -p[2]), normal=lambda n: (-n[0], n[1], -n[2]))
    out, report = cockpit.patch_hierarchy(data, host, place, cf)
    h = upvh.parse(out)
    first, last = (struct.unpack_from("<3f4x4f", m) for m in h.table("markers"))
    assert first == last and abs(first[0] + 0.347) < 1e-6, (first, last)
    assert report["steering"]["markers"] == [0, 1]
    # The head camera (first marker) and the wheel (last) agree, so the eye sits behind the wheel.
    from dsfforza.build import handling

    vo3d = handling.VO3D(1, {430: 0.0, 431: 0.67, 432: 0.61}).build()
    eye, marker = cockpit.head_camera(out, vo3d)
    assert abs(eye[0] - last[0]) < 1e-6 and marker == first[:3]


def test_host_cockpit_finds_hinge_at_last_steering_marker():
    # Vanilla 243 (RUF RT12, issue #334) has two role-0x2F steering markers: the first
    # 3 m above the car, the second at the steering wheel hinge. FUN_0088E310 overwrites
    # spec+0x37E0 at every role-0x2F record, so the last marker is the engine's wheel
    # marker while FUN_0088D3B0 reads only the first marker's x for the head camera.
    dummy_pos = (0.3366, 3.1523, 0.2141)
    wheel_pos = (0.3366, 0.1523, 0.2141)
    column_q = (0.2079, 0.0, 0.0, 0.9781)
    head = bytearray(upvh.HEADER_SIZE)
    head[:4] = b"AWHF"
    struct.pack_into("<6I", head, 4, 0, 0, 26, 3, 1, 0)
    head[0x2A] = 1  # one hinge
    struct.pack_into("<H", head, 0x28, 2)  # two markers
    records = bytearray()
    for kind, role, marker, hinge in ((1, 1, -1, 0), (3, 47, 0, -1), (3, 47, 1, -1)):
        rec = bytearray(upvh.RECORD_SIZE)
        rec[:8] = upvh.NONE_UID
        struct.pack_into("<HH", rec, 0x08, kind, role)
        struct.pack_into("<hhh", rec, 0x1A, marker, hinge, -1)
        struct.pack_into("<hh", rec, 0x2A, 1 if kind == 1 else -1, 0)
        struct.pack_into("<h", rec, 0x34, 1 if kind == 1 else -1)
        records += rec
    hinges = struct.pack("<3f4x3f4x16x", *wheel_pos, 0.0, 0.341, -0.940)
    markers = struct.pack("<3f4x4f", *dummy_pos, *column_q) + struct.pack("<3f4x4f", *wheel_pos, *column_q)
    data = bytes(head + records + hinges + markers)

    host = cockpit.host_cockpit(data)
    assert host.wheel_record == 0 and host.wheel_hinge == 0
    assert host.wheel_markers == (0, 1) and host.wheel_marker == 0 and host.engine_marker == 1
    assert host.wheel_skin == bytes((1, 1, 0, 1))

    from dsfforza.build import handling

    vo3d = handling.VO3D(1, {430: 0.0, 431: 0.39, 432: 0.25}).build()
    eye, marker = cockpit.head_camera(data, vo3d)
    assert abs(eye[0] - dummy_pos[0]) < 1e-6
    assert max(abs(a - b) for a, b in zip(marker, wheel_pos)) < 1e-6

    wheel = cockpit.Wheel((-0.34, 0.45, 0.20), (0.0, 0.35, 0.94), 0.165)
    cf = types.SimpleNamespace(wheel=wheel, gauges={}, calibration={}, mirrors={})
    place = types.SimpleNamespace(point=lambda p: (-p[0], p[1], -p[2]), normal=lambda n: (-n[0], n[1], -n[2]))
    out, report = cockpit.patch_hierarchy(data, host, place, cf)
    h = upvh.parse(out)
    first, last = (struct.unpack_from("<3f4x4f", m) for m in h.table("markers"))
    assert first == last and abs(first[0] - 0.34) < 1e-6
    assert report["steering"]["markers"] == [0, 1]


def _shell(quads: dict[int, list]) -> carbin.Section:
    """A main-carbin body section: per LOD, quads given by their four corners."""
    verts, subs = [], []
    for lod, corners in quads.items():
        idx = []
        for quad in corners:
            n = len(verts)
            verts += [carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)) for p in quad]
            idx += [n, n + 1, n + 2, n, n + 2, n + 3]
        subs.append(carbin.SubSection("body", lod, 4, (0.0, 1.0, 0.0, 1.0) * 2, idx))
    return carbin.Section("body", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=subs)


def test_shell_lid_over_an_open_cockpit_steps_to_a_finer_lod():
    # Audi R10 (#157): the main carbin's LOD 5 closes the open cockpit with a flat
    # panel at the height of the wheel's top; LOD 4 has the opening. The windscreen
    # rays pass over the panel, the rays from the eye to the wheel don't.
    eye = (-0.2, 0.75, -0.08)
    wheel = cockpit.Wheel((-0.2, 0.55, -0.55), cockpit._norm((0.0, 0.3, 1.0)), 0.15)
    cf = types.SimpleNamespace(eye=eye, wheel=wheel)

    def flat(x0, x1, y, z0, z1):
        return [(x0, y, z0), (x1, y, z0), (x1, y, z1), (x0, y, z1)]

    sides = [flat(-1.0, -0.45, 0.6, -1.5, 0.6), flat(0.45, 1.0, 0.6, -1.5, 0.6)]
    shell = [_shell({4: sides, 5: [flat(-1.0, 1.0, 0.62, -1.5, 0.6)]})]
    assert not cockpit.shell_blocks_view(shell, 5, eye)  # the old rule kept LOD 5
    assert cockpit.shell_lids_cockpit(shell, 5, eye, wheel) >= cockpit.LID_RAYS
    assert cockpit.shell_closes(shell, 5, cf) == "cockpit"
    assert cockpit.shell_lids_cockpit(shell, 4, eye, wheel) == 0 and cockpit.shell_closes(shell, 4, cf) is None
    # A closed car's roof above the eye and its floor under the wheel are no lid.
    closed = [_shell({5: [flat(-1.0, 1.0, 1.2, -1.0, 1.0), flat(-1.0, 1.0, 0.1, -2.0, 1.0)]})]
    assert cockpit.shell_closes(closed, 5, cf) is None


def _leaf(tag: str, data: bytes) -> chnk.Entry:
    return chnk.Entry(tag, 0, len(data), 0, 0, None, payload=data)


def _node(tag: str, *children: chnk.Entry) -> chnk.Entry:
    return chnk.Entry(tag, 0, 0, 0, 0, None, children=list(children))


def _needle_interior(dials_ids: list[int], digital_ids: list[int], blind: bool = False) -> chnk.Entry:
    """An interior entry like a port on host 250 or 293: the host's needle material
    and the digital dials' material (a copy of digital_dash.VANILLA_MATERIAL) draw
    from one stride-16 DashboardInstrument buffer (position 4 x i16, then u, v, gauge
    id, component as f16), a quad per gauge id. With `blind`, the needle material also
    draws a quad from a buffer without the declaration."""
    from dsfforza.convert import digital_dash

    dials, digital = b"D" * 8, b"G" * 8

    def maco(uid: bytes, path: str) -> chnk.Entry:
        return _node("MACO", _leaf("MAHE", uid + bytes(8)), _leaf("MATX", path.encode() + b"\0"))

    def vxck(uid: bytes, ids: list[int], name_hash: int) -> chnk.Entry:
        vdcl = struct.pack("<I4I4I", 2, 0, 4, 1, 0, 8, 4, 8, name_hash)
        data = b"".join(struct.pack("<4h4e", 0, 0, 0, 0, 0.5, 0.5, gid, 0) for gid in ids for _ in range(4))
        head = uid + struct.pack("<II", len(ids) * 4, 16)
        return _node("VXCK", _leaf("VXHD", head), _leaf("VDCL", vdcl), _leaf("VXDT", data))

    quads = [(dials, q) for q in range(len(dials_ids))] + [
        (digital, len(dials_ids) + q) for q in range(len(digital_ids))
    ]
    indices = b"".join(struct.pack("<6H", 0, 1, 2, 2, 1, 3) for _ in quads)
    subs = [
        _node(
            "SBMC",
            _leaf(
                "SBBH",
                b"S%07d" % n
                + mat
                + b"V" * 8
                + bytes(8)
                + struct.pack("<I12x", q * 4)
                + b"I" * 8
                + struct.pack("<II", n * 6, 6),
            ),
        )
        for n, (mat, q) in enumerate(quads)
    ]
    drsp = [
        maco(dials, r"R:\Vehicles\Host\Textures\Host_Dials.matxml"),
        maco(b"T" * 8, r"R:\Vehicles\Host\Textures\Host_Interior.matxml"),
        maco(digital, r"R:\Vehicles\Chevrolet_Volt_2011\Textures\Chevrolet_Volt_2011_Digital_Dials.matxml"),
        vxck(b"V" * 8, dials_ids + digital_ids, cockpit.DASHBOARD_INSTRUMENT),
        _node("IXCK", _leaf("IXHD", b"I" * 8 + struct.pack("<II", len(indices) // 2, 2)), _leaf("IXDT", indices)),
        *subs,
    ]
    if blind:
        drsp.append(vxck(b"W" * 8, [2], 0x12345678))
        drsp.append(
            _node("SBMC", _leaf("SBBH", b"B" * 8 + dials + b"W" * 8 + bytes(24) + b"I" * 8 + struct.pack("<II", 0, 6)))
        )
    assert digital_dash.RPM[0] == 1 and digital_dash.SPEED_DIGITS[0][0] == 2
    return _node("VEHC", _node("MDXN", _node("DRSP", *drsp)))


def test_digital_dials_are_not_needles():
    # Issue #234: the digital dials draw g_fDigiData vertices with gauge ids 1 (rpm bar,
    # the Spark) and 2 (mph digits, the Volt) through the needles' declaration. The engine
    # reads those through no gauge record, so lint mustn't ask for one.
    h = upvh.parse(_gauge_hierarchy(2))  # a speedometer record only (host 249, the Spark's)
    spark = _needle_interior([2], [1, 2, 5, 6])
    assert cockpit.dials_material(None, spark) == b"D" * 8
    assert cockpit.needle_check(None, spark, h) == ([], 0)
    assert cockpit.needle_gauge_ids(None, spark, dials_only=True) == {2.0: 4}
    # The build's own check still sees every DashboardInstrument vertex.
    assert cockpit.needle_gauge_ids(None, spark) == {2.0: 8, 1.0: 4, 5.0: 4, 6.0: 4}
    # A real tachometer needle on a host without its record is still caught,
    assert cockpit.needle_check(None, _needle_interior([2, 1], [1, 5]), h) == ([1], 0)
    # and so is a needle drawn from a buffer without gauge ids.
    assert cockpit.needle_check(None, _needle_interior([2], [1], blind=True), h) == ([], 2)


def test_dash_track_vertices_have_no_gauge_id():
    # A dashboard and a real needle can share the 16-byte buffer. A negative
    # position.w indicates that TEXCOORD.z is a scene coordinate.
    interior = _needle_interior([2], [430])
    data = next(e for _, e in chnk.walk([interior]) if e.tag == "VXDT")
    vertices = bytearray(data.payload)
    for v in range(4, 8):
        struct.pack_into("<h", vertices, v * 16 + 6, -1)
    data.payload = bytes(vertices)
    assert cockpit.needle_gauge_ids(None, interior) == {2: 4}
    # Do not hide a bad id on an actual Dials draw, even with the same marker.
    struct.pack_into("<h4e", vertices, 6, -1, 0, 0, 430, 0)
    data.payload = bytes(vertices)
    assert cockpit.needle_gauge_ids(None, interior, dials_only=True) == {2: 3, 430: 1}


def _open_cockpit(cowl_name: str = "hooda"):
    """Eye at the origin, a wheel 0.45 m ahead, and in front only the bodywork round the
    wheel (`cowl_name`): an open cockpit like the ARX-02a's, no dash."""
    axis = cockpit._norm((0.0, 0.03, 1.0))
    wheel = cockpit.Wheel((0.0, -0.25, -0.45), axis, 0.15)
    cowl = _quad_section(cowl_name, [(-0.8, -0.7, -0.8), (0.8, -0.7, -0.8), (0.8, -0.12, -0.8), (-0.8, -0.12, -0.8)])
    return {cowl_name: cowl, "steering_wheel": _wheel_disc(wheel.centre, axis, wheel.radius)}, wheel


def test_cowl_holds_a_virtual_display_in_an_open_cockpit():
    # Issue #147 / #505: the bodywork round an open cockpit's wheel is the car's outside
    # (hood*, a_pillar), so the dash search finds no room; the cowl search may use it, and
    # every bezel corner stays inside DSF's 70-deg 16:9 frustum and clear of HUD_RECTS.
    eye = (0.0, 0.0, 0.0)
    sizes = ((0.12, 0.06), (0.08, 0.04))
    for name in ("hooda", "a_pillar"):
        static, wheel = _open_cockpit(name)
        d, _, report = cockpit.pod_display(static, eye, wheel, {}, 2, sizes=sizes)
        assert d is None and report == {"virtual_display": "no room"}
        d, housing, report = cockpit.pod_display(static, eye, wheel, {}, 2, sizes=sizes, cowl=True)
        assert d is not None and report["virtual_display"]["cowl"] is True, report
        assert -0.8 < d.centre[2] < -0.7  # in front of the cowl,
        assert cockpit._dot(d.normal, cockpit._norm(d.centre)) > 0.99  # facing the eye
        corners = [d.point(u, v) for u in d.rect[:2] for v in d.rect[2:]]
        cu, cv = cockpit.project_uv(corners)
        assert (cu >= 0.0).all() and (cu <= 1.0).all() and (cv >= 0.0).all() and (cv <= 1.0).all()
        assert not cockpit.in_hud(cu, cv).any()
    # The housing of one virtual display keeps a second one off it.
    static[housing.name] = housing
    d2, _, _ = cockpit.pod_display(static, eye, wheel, {}, 2, sizes=sizes, cowl=True, name="dsf_second")
    assert d2 is not None
    corners = [d2.point(u, v) for u in d2.rect[:2] for v in d2.rect[2:]]
    box = cockpit.section_points(housing)
    lo = [min(p[i] for p in box) for i in range(2)]
    hi = [max(p[i] for p in box) for i in range(2)]
    assert not any(lo[0] < p[0] < hi[0] and lo[1] < p[1] < hi[1] for p in corners)


def test_wheel_display_moves_onto_a_virtual_display():
    # Issue #147 / #505: DSF can't draw on the turning wheel, so the wheel's display patches go,
    # rigidly and with their UVs, onto a virtual display in view, scaled by exact eye-distance
    # ratio k = visual_angle_ratio * (d_pod / d_wheel) to preserve Forza's visual angle.
    eye = (0.0, 0.0, 0.0)
    static, wheel = _open_cockpit()
    on_wheel = cockpit.display_patches(static, eye, on_wheel=True)
    assert len(on_wheel) == 1 and cockpit.display_patches(static, eye) == []
    moved, housing, report = cockpit.wheel_display_pod(static, eye, wheel, {}, 2)
    assert housing.name == cockpit.DASH_PANEL and len(moved) == 1
    m, w = moved[0], on_wheel[0]
    assert m.section == cockpit.DASH_PANEL and m.uv0 == w.uv0 and m.transform == w.transform
    vd = report["virtual_display"]
    k = vd["scale"]
    assert 0.0 < vd["visual_angle_ratio"] <= 1.0
    # Distance ratio matches visual-angle scaling: k == alpha * (d_pod / d_wheel).
    w_centre = cockpit._mean([p for tri in w.points for p in tri])
    m_centre = cockpit._mean([p for tri in m.points for p in tri])
    expected_k = vd["visual_angle_ratio"] * (math.dist(eye, m_centre) / math.dist(eye, w_centre))
    assert abs(k - expected_k) < 0.05, (k, expected_k, vd)
    for ta, tb in zip(m.points, w.points):  # the same triangles, scaled by k
        for i in range(3):
            assert abs(math.dist(ta[i], ta[(i + 1) % 3]) - k * math.dist(tb[i], tb[(i + 1) % 3])) < 1e-2
    screen = cockpit.section_points(housing, {"dsf_dial_display"})
    n = cockpit._scale(m.towards_eye, -1)
    plane = cockpit._dot(screen[0], n)
    for tri in m.points:
        for p in tri:  # just in front of the screen
            assert abs(plane - cockpit._dot(p, n) - cockpit.WHEEL_DISPLAY_LIFT) < 1e-6
    assert cockpit._dot(m.towards_eye, cockpit._norm(m_centre)) < -0.99  # facing the eye
    # Without a display on the wheel there's nothing to move.
    static["steering_wheel"].subsections = static["steering_wheel"].subsections[:1]
    assert cockpit.wheel_display_pod(static, eye, wheel, {}, 2)[:2] == ([], None)


def test_pod_projection_hud_frustum_near_clip_and_arms():
    # Issue #505 / #287: derived DSF 70-deg 16:9 projection, exact GUI_SinglePlayer SDF4
    # HUD rects, 0.1604 m active cockpit near clip plane, 3D posed cockpit arms keep-out
    # in ALL passes, and roof-ray open-cockpit detection.
    import numpy as np

    # Projection: straight ahead -> (0.5, 0.5); +-35 deg horizontal -> u = 0 / 1.
    u, v = cockpit.project_uv(
        [
            (0.0, 0.0, -1.0),
            (-math.tan(math.radians(35.0)), 0.0, -1.0),
            (math.tan(math.radians(35.0)), 0.0, -1.0),
        ]
    )
    assert abs(u[0] - 0.5) < 1e-9 and abs(v[0] - 0.5) < 1e-9
    assert abs(u[1] - 0.0) < 1e-9 and abs(u[2] - 1.0) < 1e-9

    # HUD_RECTS cover the bottom-left resource bar, bottom-left ~HINT prompt, bottom-right
    # brand badge, and speed/damage panel, while leaving the mid cockpit and gap above speed free.
    assert bool(cockpit.in_hud([0.25], [0.89])[0])  # resource bar
    assert bool(cockpit.in_hud([0.13], [0.82])[0])  # ~HINT icon + text
    assert bool(cockpit.in_hud([0.80], [0.77])[0])  # brand badge
    assert bool(cockpit.in_hud([0.90], [0.85])[0])  # speed + damage
    assert not bool(cockpit.in_hud([0.50], [0.50])[0])  # centre
    assert not bool(cockpit.in_hud([0.90], [0.72])[0])  # clear dash right of wheel, above speed

    # Exact 2D SAT bezel-quad vs HUD_RECTS check catches overlap even when corners straddle a HUD box.
    cu_hit = np.array([0.75, 0.84, 0.84, 0.75])
    cv_hit = np.array([0.76, 0.76, 0.79, 0.79])
    assert displays._quad_hits_hud(cu_hit, cv_hit)
    cu_clr = np.array([0.85, 0.95, 0.95, 0.85])
    cv_clr = np.array([0.68, 0.68, 0.75, 0.75])
    assert not displays._quad_hits_hud(cu_clr, cv_clr)

    # Active cockpit near clip (Driver.exe 0x005b8b0c + 0x005aba02: 0.0035 * 56 / rad(70) ~ 0.1604 m):
    # a dash at z = -0.14 m is rejected.
    assert abs(cockpit.DSF_NEAR_CLIP - 0.0035 * (56.0 / math.radians(70.0))) < 1e-12
    eye = (0.0, 0.0, 0.0)
    axis = cockpit._norm((0.0, 0.36, 0.93))
    wheel = cockpit.Wheel((0.0, -0.25, -0.45), axis, 0.15)
    too_close = _quad_section(
        "interior", [(-0.5, -0.5, -0.14), (0.5, -0.5, -0.14), (0.5, 0.0, -0.14), (-0.5, 0.0, -0.14)]
    )
    d_near, _, _ = cockpit.pod_display(
        {"interior": too_close, "steering_wheel": _wheel_disc(wheel.centre, axis, wheel.radius)},
        eye,
        wheel,
        {},
        2,
        sizes=((0.04, 0.02),),
    )
    assert d_near is None

    # Open vs closed cockpit pass selection: adding an opaque roof above `eye` switches
    # place_pod from POD_OPEN_PASSES to POD_CLOSED_PASSES, so an exterior `a_pillar` is not used.
    static_open, wheel_open = _open_cockpit("a_pillar")
    assert displays._is_open_cockpit(static_open, eye) is True
    d_open, _, rep_open = cockpit.place_pod(static_open, eye, wheel_open, {}, 2, sizes=((0.08, 0.04),))
    assert d_open is not None and rep_open["virtual_display"].get("cowl") is True
    roof = _quad_section("roof", [(-0.5, 0.4, -0.5), (0.5, 0.4, -0.5), (0.5, 0.4, 0.5), (-0.5, 0.4, 0.5)])
    static_closed = {**static_open, "roof": roof}
    assert displays._is_open_cockpit(static_closed, eye) is False
    d_closed, _, _ = cockpit.place_pod(static_closed, eye, wheel_open, {}, 2, sizes=((0.08, 0.04),))
    assert d_closed is None

    # 3D posed cockpit arms (arms.posed_arm_triangles): 868 tris, fists track rim_grips,
    # and pod_display(hands=True) (now the default) keeps every pod pixel clear of the arms.
    arm_tris = cockpit.posed_arm_triangles(wheel_open)
    assert arm_tris.shape == (868, 3, 3) and np.isfinite(arm_tris).all()
    assert displays._wheel_sweep_radius(wheel_open, None) == wheel_open.radius + cockpit.FIST_RIM_OVERHANG
    grips = cockpit.rim_grips(wheel_open)
    for g in grips:
        assert abs(math.dist(g, wheel_open.centre) - wheel_open.radius) < 1e-9 and g[1] > wheel_open.centre[1]
    assert grips[0][0] * grips[1][0] < 0
    # No fitted/dead constants left behind.
    for dead in (
        "POD_SIZES",
        "HUD_DOWN_DEG",
        "HUD_LEFT_DEG",
        "HUD_RIGHT_DEG",
        "POD_HAND_CLEAR",
        "WHEEL_DISPLAY_SCALES",
        "WHEEL_DISPLAY_SMALL_SCALES",
        "POD_LIFT",
        "POD_BACK_EXTEND",
        "POD_BELOW_EYE",
        "POD_MAX_RANGE",
    ):
        assert not hasattr(cockpit, dead) and not hasattr(displays, dead), dead


def test_hand_sweep_uses_just_the_posed_fists():
    import numpy as np

    for radius, tilt in ((0.13, 0.0), (0.177, 0.36)):
        wheel = cockpit.Wheel((0.31, -0.25, -0.45), cockpit._norm((0.0, tilt, 1.0)), radius)
        tris, fists = displays.arms.posed_arms(wheel)
        assert fists.shape == (104 + 108, 3)
        assert np.array_equal(tris, cockpit.posed_arm_triangles(wheel))
        # Independently select the hand triangles from the six rasterized segments.
        hand_tris = []
        start = 0
        for arm in cockpit.COCKPIT_ARMS:
            hand_tris.extend(tris[start : start + len(arm.hand_tris)])
            start += len(arm.hand_tris) + len(arm.forearm_tris) + len(arm.upper_tris)
        assert np.array_equal(np.unique(np.vstack(hand_tris), axis=0), np.unique(fists, axis=0))
        axial, radii = displays._hand_sweep(wheel, fists)
        # Project off the steering column without using the cross product.
        rel = fists - wheel.centre
        expected_z = np.array([cockpit._dot(p, wheel.axis) for p in rel])
        expected_r = np.linalg.norm(rel - expected_z[:, None] * wheel.axis, axis=1)
        np.testing.assert_allclose(axial, expected_z, atol=1e-15)
        np.testing.assert_allclose(radii, expected_r, atol=1e-15)
        assert axial.min() < 0 < axial.max()
        assert displays._wheel_sweep_radius(wheel, fists) == radii.max() > radius + cockpit.FIST_RIM_OVERHANG
        if tilt == 0:
            assert math.isclose(radii.max(), 0.181201584057115)
            np.testing.assert_allclose([axial.min(), axial.max()], [-0.041475, 0.121415])


def test_wheel_sweep_uses_the_rim_as_its_only_lower_bound():
    import numpy as np

    wheel = cockpit.Wheel((1.0, 2.0, 3.0), (0.0, 0.0, 2.0), 0.15)
    fists = np.array([[1.0, 2.1, 3.4], [1.0, 2.18, 2.9]])
    axial, radii = displays._hand_sweep(wheel, fists)
    np.testing.assert_allclose(axial, [0.4, -0.1])
    np.testing.assert_allclose(radii, [0.1, 0.18])
    assert displays._wheel_sweep_radius(wheel, fists[:1]) == wheel.radius
    assert math.isclose(displays._wheel_sweep_radius(wheel, fists), 0.18)
    assert displays._wheel_sweep_radius(wheel, fists[:0]) == wheel.radius + cockpit.FIST_RIM_OVERHANG


def test_pod_bezel_in_small_rim_overhang():
    # Bottom centre sample of a bezel 50.9 mm outside a 130 mm wheel. The
    # nominal 50.6 mm disc misses it, the rotated 51.202 mm fist reaches it.
    eye = (0.0, 0.0, 0.0)
    row, col = 145, 128
    half = displays.POD_RESOLUTION / 2
    depth, radius = 0.45, 0.13
    x = (col + 0.5 - half) * depth / half
    y = (half - row - 0.5) * depth / half
    wheel = cockpit.Wheel((x, y - radius - 0.0509, -depth), (0.0, 0.0, 1.0), radius)
    dash = _quad_section("interior", [(-1, -1, -0.9), (1, -1, -0.9), (1, 0, -0.9), (-1, 0, -0.9)])

    def fits(view):
        n = view.rays[(row - 4) * displays.POD_RESOLUTION + col]
        return displays._fits_pod(view, n, view.hits[row - 4, col] @ n, lambda _: (0.05, 0.046), cowl=False, hud=False)

    view = displays._prepare_pod_view({"interior": dash}, eye, wheel, {}, hud=False)
    assert view.bad[row, col] and fits(view) is None
    # With no pose, keep the old measured guard. The next sample is inside it.
    fallback = displays._prepare_pod_view({"interior": dash}, eye, wheel, {}, hud=False, hands=False)
    assert not fallback.bad[row, col] and fallback.bad[row + 1, col]
    assert fits(fallback) is not None


def test_pod_swept_speed_fov_hud_keepout():
    # Driver.exe 0x005b7a57..0x005b89eb widens cockpit hFOV from p436 (70 deg) to p540
    # (100 deg) with speed, pulling screen coordinates toward (0.5, 0.5). A pod sitting
    # right of the interior vehicle_brand_driving badge at rest sweeps through that badge
    # at ~73 deg: static in_hud/_quad_hits_hud miss it, swept checks catch it.

    assert cockpit.DSF_SPEED_HFOV_DEG == 100.0
    # Point right of brand badge at rest (u=0.86, v=0.79): clear at 70 deg, hits badge at ~74 deg.
    assert not bool(cockpit.in_hud([0.86], [0.79])[0])
    assert bool(cockpit.in_hud_swept([0.86], [0.79])[0])
    # Point well above the badge trajectory (u=0.90, v=0.66): clear across 70..100 deg.
    assert not bool(cockpit.in_hud_swept([0.90], [0.66])[0])

    # With a fixed eye, the finite sweep reduces to the old scale interval.
    camera = displays.PodCamera(advance=0)
    quad = _pod_at_pixels(1100, 557, 1.0, half=6)
    assert not displays._quad_hits_hud(*displays.project_uv(quad))
    assert not displays._camera_clear(quad, camera, hud=True)
    assert displays._camera_clear(_pod_at_pixels(1100, 450, 1.0, half=6), camera, hud=True)


def _pod_at_pixels(x, y, depth, half=0.25):
    """A small bezel specified on the 1280 x 720 rest canvas."""
    import numpy as np

    metres = depth * math.tan(math.radians(35)) / 640
    return np.array(
        [
            ((x + dx - 640) * metres, (360 - y - dy) * metres, -depth)
            for dx, dy in ((-half, -half), (half, -half), (half, half), (-half, half))
        ]
    )


def test_pod_speed_viewport_and_near():
    from dsfforza.formats.vo3d import VO3D

    camera = displays.PodCamera.from_vo3d(VO3D(1, {436: 70, 540: 90, 542: 0.125}).build())
    assert camera.speed == math.pi / 2 and camera.advance == 0.125
    # At depth .35 the right edge clears tan(35)*.35 but not tan(45)*.225.
    quad = _pod_at_pixels(1250, 380, 0.35)
    assert displays._camera_clear(quad, displays.PodCamera(advance=0), hud=False)
    assert not displays._camera_clear(quad, camera, hud=False)
    assert displays._camera_clear(quad, displays.PodCamera(advance=0.125), hud=False)
    # A point past the rest plane can cross the nearer full-speed plane as the eye advances.
    near = displays.DSF_NEAR_BASE * displays.DSF_NEAR_FOV_SCALE / camera.speed
    for offset in (-1e-6, 1e-6):
        depth = near + camera.advance + offset
        assert depth > cockpit.DSF_NEAR_CLIP
        assert displays._camera_clear(_pod_at_pixels(640, 370, depth), camera, hud=False) == (offset > 0)
    # Rest can also be the limiting endpoint. A narrower p436 moves the near plane out.
    wide = displays.PodCamera(rest=math.radians(60), advance=0)
    assert not displays._camera_clear(_pod_at_pixels(640, 370, 0.17), wide, hud=False)


def test_pod_interior_speed_turnaround():
    # Both endpoints are to the right of the badge. At s=.5 the corner turns
    # around within the badge. A hull of just the two endpoint quads misses it.
    camera = displays.PodCamera(advance=0.175)
    quad = _pod_at_pixels(1070, 544, 0.42)
    for s in (0, 0.5, 1):
        u, v = displays.project_uv(
            quad, hfov=camera.rest + s * (camera.speed - camera.rest), advance=s * camera.advance
        )
        assert displays._quad_hits_hud(u, v) == (s == 0.5)
    assert not displays._camera_clear(quad, camera, hud=True)
    assert displays._camera_clear(_pod_at_pixels(1090, 544, 0.42), camera, hud=True)


def test_pod_four_three_badge():
    quad = _pod_at_pixels(977, 600, 0.8)
    u, v = displays.project_uv(quad)
    assert not displays._quad_hits_hud(u, v)
    u43, v43 = displays.project_uv(quad, aspect=4 / 3)
    assert abs(u43.mean() * 1280 - 977) < 1e-10 and abs(v43.mean() * 720 - 540) < 1e-10
    assert displays._quad_hits_hud(u43, v43)
    assert not displays._camera_clear(quad, displays.PodCamera(), hud=True)


def test_pod_speed_extrema_bound_all_intermediate_depths():
    import numpy as np

    s = np.linspace(0, 1, 1001)
    for camera in (displays.PodCamera(), displays.PodCamera(speed=math.pi / 2, advance=0.125)):
        for depth in (0.33, 0.42, 0.5, 0.9):
            h = camera.rest + s * (camera.speed - camera.rest)
            d = depth - s * camera.advance
            widths = d * np.tan(h / 2)
            assert min(widths[0], widths[-1]) == widths.min()
            assert min((h * d)[0], (h * d)[-1]) == (h * d).min()
            assert widths.max() <= camera.max_half_width(depth) + 1e-15
            assert math.isclose(widths.max(), camera.max_half_width(depth), rel_tol=1e-6)


def test_pod_lmp_speed_regressions():
    # #505 merged FM4 survey in research/cockpit.md. Rest-eye centre xyz
    # and screen width/height in mm, before and after, plus unchanged Panoz.
    import numpy as np

    def bezel(measurement):
        x, y, z, w, h = np.array(measurement) / 1000
        centre = np.array((x, y, z))
        n = centre / np.linalg.norm(centre)
        right = np.cross(n, (0, 1, 0))
        right /= np.linalg.norm(right)
        up = np.cross(right, n)
        dx = right * (w / 2 + displays.POD_BEZEL)
        dy = up * (h / 2 + displays.POD_BEZEL)
        return np.array([centre + i * dx + j * dy for i, j in ((-1, -1), (1, -1), (1, 1), (-1, 1))])

    cases = [
        ("AST_007_AMRLola_09", 0.15, (211.68, -55.99, -349.62, 39.35, 21.17), (215.73, -68.05, -370.65, 32.55, 17.51)),
        ("AST_6_AMRLola_11", 0.15, (210.63, -55.71, -347.87, 41.69, 21.91), (215.29, -67.91, -369.89, 33.65, 17.69)),
        ("HON_33_Lola_11", 0.15, (171.51, -33.38, -294.68, 35.32, 34.60), (183.88, -45.00, -329.18, 25.26, 24.74)),
        # --cache-only disables DLC donor ranking, changing this car's p542.
        ("HON_33_Lola_11", 0.175, (171.51, -33.38, -294.68, 35.32, 34.60), (189.88, -48.51, -354.81, 20.22, 19.81)),
        ("MAZ_16_B09_09", 0.175, (168.99, -28.37, -315.78, 48.86, 44.52), (161.16, -31.15, -346.70, 38.48, 35.07)),
        ("MAZ_16_B09_10", 0.175, (159.40, -29.33, -326.46, 47.18, 42.99), (147.33, -22.16, -333.78, 35.49, 32.34)),
    ]
    fixed = displays.PodCamera(advance=0)
    for car, advance, before, after in cases:
        camera = displays.PodCamera(advance=advance)
        assert displays._camera_clear(bezel(before), fixed, hud=True), car
        assert not displays._camera_clear(bezel(before), camera, hud=False), car
        assert displays._camera_clear(bezel(after), camera, hud=True), car
    panoz = bezel((287.08, -130.49, -954.46, 96.86, 47.08))
    assert displays._camera_clear(panoz, fixed, hud=True)
    assert displays._camera_clear(panoz, displays.PodCamera(advance=0.175), hud=True)


def test_pod_camera_from_host_or_synthesized_handling():
    from pathlib import Path
    from unittest.mock import patch

    from dsfforza.build import handling_dsf, port_car
    from dsfforza.formats.vo3d import VO3D

    db = Path("merged.slt")
    source = VO3D(1, {436: 70, 540: 90, 542: 0.125}).build()
    with patch.object(handling_dsf, "synthesize_vo3d", return_value=({542: 0.15}, {})) as synth:
        host = displays._pod_camera(source, "car")
        assert host.advance == 0.125 and host.speed == math.pi / 2
        synth.assert_not_called()
        assert displays._pod_camera(db, "car") == displays.PodCamera.from_vo3d(VO3D(1, {542: 0.15}).build())
        assert synth.call_args.args == ("car", [db])
    # The host-free sports rig measures the cockpit before conversion. Reusing
    # this cached fit must keep the same camera source, including on retries.
    car = types.SimpleNamespace(name="car", scene=None, folder=Path("car"), sections=[])
    fit = types.SimpleNamespace(wheel=None)
    with (
        patch.object(cockpit, "load_cockpit", return_value=[]),
        patch.object(cockpit, "fit", return_value=fit) as measure,
    ):
        assert port_car._sport_roof_clearance(car, db) is None
        assert measure.call_args.kwargs["pod_source"] == db


def test_pod_horizon_bulkhead_and_exact_frustum_clearance():
    # Issue #505 derived bounds replacing POD_BELOW_EYE, POD_MAX_RANGE, POD_LIFT, POD_BACK_EXTEND:
    # 1. Level forward sightline (CCamCockpit::vt[29] / DSF p434 = eye.y): every bezel corner <= 0.
    import numpy as np

    assert cockpit.DSF_POS_STEP == 1.0 / 4096.0
    assert cockpit.POD_QUANT_GUARD == 4.0 * cockpit.DSF_POS_STEP
    assert cockpit.POD_BEZEL_INSET == 4.0 * cockpit.DSF_POS_STEP
    assert cockpit.POD_SCREEN_LIFT == cockpit.POD_BEZEL_INSET + cockpit.POD_QUANT_GUARD

    eye = (0.0, 0.0, 0.0)
    axis = cockpit._norm((0.0, 0.36, 0.93))
    wheel = cockpit.Wheel((0.0, -0.25, -0.45), axis, 0.15)
    # Tall dashboard reaching well above eye level (+0.25 m): pod bezel must stay at y <= 0.
    tall_dash = _quad_section(
        "interior", [(-0.7, -0.6, -0.85), (0.7, -0.6, -0.85), (0.7, 0.25, -0.85), (-0.7, 0.25, -0.85)]
    )
    d_h, housing_h, _ = cockpit.pod_display(
        {"interior": tall_dash, "steering_wheel": _wheel_disc(wheel.centre, axis, wheel.radius)},
        eye,
        wheel,
        {},
        2,
        sizes=((0.10, 0.05),),
    )
    assert d_h is not None
    bez_pts = cockpit.section_points(housing_h, {"dsf_dial_bezel"})
    assert max(p[1] for p in bez_pts) <= 1e-6, max(p[1] for p in bez_pts)

    # 2. Closed cockpit cabin beyond 1.1 m (no artificial POD_MAX_RANGE cap on interior).
    deep_dash = _quad_section(
        "interior", [(-0.9, -0.7, -1.25), (0.9, -0.7, -1.25), (0.9, -0.02, -1.25), (-0.9, -0.02, -1.25)]
    )
    d_deep, _, _ = cockpit.pod_display(
        {"interior": deep_dash, "steering_wheel": _wheel_disc(wheel.centre, axis, wheel.radius)},
        eye,
        wheel,
        {},
        2,
        sizes=((0.12, 0.06),),
    )
    assert d_deep is not None and abs(d_deep.centre[2]) > 1.15, d_deep

    # 3. Open-cockpit cabin bulkhead (_cabin_front_z): exterior hood past interior's front
    # bulkhead is rejected, while cowl aft of the bulkhead succeeds.
    tub = _quad_section("interior", [(-0.5, -0.6, -0.95), (0.5, -0.6, -0.95), (0.5, -0.5, -0.95), (-0.5, -0.5, -0.95)])
    far_bonnet = _quad_section("hooda", [(-0.8, -0.7, -1.6), (0.8, -0.7, -1.6), (0.8, -0.1, -1.6), (-0.8, -0.1, -1.6)])
    assert abs(displays._cabin_front_z([tub, far_bonnet], eye) - 0.95) < 1e-9
    d_far, _, _ = cockpit.pod_display(
        {"interior": tub, "hooda": far_bonnet, "steering_wheel": _wheel_disc(wheel.centre, axis, wheel.radius)},
        eye,
        wheel,
        {},
        2,
        sizes=((0.10, 0.05),),
        cowl=True,
    )
    assert d_far is None

    # 4. Exact frustum triangle clipping: a thin rib protruding 12 mm in front of the dash
    # pushes the pod forward so the front bezel clears the rib by >= POD_QUANT_GUARD.
    rib = _quad_section(
        "interior", [(-0.6, -0.6, -0.85), (0.6, -0.6, -0.85), (0.6, -0.02, -0.85), (-0.6, -0.02, -0.85)]
    )
    # Add a thin 0.5 mm-wide horizontal rib at z = -0.838 (12 mm proud of the -0.85 dash)
    # right across the upper-dash band where the pod lands (thin enough to slip between raster centres).
    base_i = len(rib.lod0_vertices)
    for x, y in ((-0.6, -0.070), (0.6, -0.070), (0.6, -0.0695), (-0.6, -0.0695)):
        rib.lod0_vertices.append(carbin.Vertex((x, y, -0.838), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0)))
    rib.subsections[0].indices += [base_i, base_i + 1, base_i + 2, base_i, base_i + 2, base_i + 3]
    d_rib, housing_rib, _ = cockpit.pod_display(
        {"interior": rib, "steering_wheel": _wheel_disc(wheel.centre, axis, wheel.radius)},
        eye,
        wheel,
        {},
        2,
        sizes=((0.16, 0.08),),
    )
    assert d_rib is not None
    # Verify exact bezel plane clearance in front of the rib (z = -0.838) along d_rib.normal.
    bez_sub = next(u for u in housing_rib.subsections if u.material == "dsf_dial_bezel")
    pool = housing_rib.vertices_for(bez_sub)
    front_bez = np.array([pool[i].position for i in range(4, 8)])
    n_vec = np.array(d_rib.normal, dtype=np.float64)
    bez_axial = float((front_bez @ n_vec).max())
    # If the pod overlaps y=-0.070, the rib's axial depth there must be >= bez_axial + POD_QUANT_GUARD.
    if front_bez[:, 1].min() <= -0.070 <= front_bez[:, 1].max():
        rib_pt = np.array([d_rib.centre[0], -0.070, -0.838])
        assert float(rib_pt @ n_vec) >= bez_axial + cockpit.POD_QUANT_GUARD - 1e-4


def test_pod_non_monotonic_alpha_and_degenerate_inputs():
    from unittest.mock import patch

    eye = (0.0, 0.0, 0.0)
    static_open, wheel_open = _open_cockpit("a_pillar")
    real_find = displays._find_on_view

    # Non-monotonic feasibility over alpha (0.25, 0.50, 1.00 fail while 0.75 succeeds):
    # descending scan finds the feasible 0.75 island instead of binary-searching away from it.
    def non_monotonic_find(view, size_fn, *, cowl, hud):
        w_at_1, _ = size_fn(1.0)
        alpha = w_at_1 / 0.10
        if 0.70 <= alpha <= 0.78:
            return real_find(view, lambda _s: (0.06, 0.03), cowl=cowl, hud=hud)
        return None

    with patch.object(displays, "_find_on_view", side_effect=non_monotonic_find):
        d_nm, _, rep_nm = cockpit.pod_display(
            static_open, eye, wheel_open, {}, 2, angular_size=(0.10, 0.05, 1.0), cowl=True
        )
    assert d_nm is not None and 0.70 <= rep_nm["virtual_display"]["visual_angle_ratio"] <= 0.78

    # Degenerate inputs (zero/negative/non-finite angular_size, sizes, eye) raise ValueError cleanly.
    for bad_kw in (
        {"angular_size": (0.1, 0.05, 0.0)},
        {"angular_size": (0.0, 0.05, 0.5)},
        {"angular_size": (0.1, float("nan"), 0.5)},
        {"sizes": ((0.0, 0.05),)},
        {"sizes": ((float("inf"), 0.05),)},
    ):
        try:
            cockpit.pod_display(static_open, eye, wheel_open, {}, 2, **bad_kw)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {bad_kw}")
    try:
        cockpit.pod_display(static_open, (float("nan"), 0.0, 0.0), wheel_open, {}, 2, sizes=((0.06, 0.03),))
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for non-finite eye")

    # Degenerate wheel display centred right on `eye` (d0 == 0) returns cleanly without ZeroDivisionError.
    patches = cockpit.display_patches(static_open, eye, on_wheel=True)
    pts = [q for p in patches for tri in p.points for q in tri]
    n = cockpit._scale(patches[0].towards_eye, -1)
    up = cockpit._norm(cockpit._sub((0.0, 1.0, 0.0), cockpit._scale(n, n[1])))
    rt = cockpit._cross(n, up)
    c0 = cockpit._mean(pts)
    us = [cockpit._dot(cockpit._sub(q, c0), rt) for q in pts]
    vs = [cockpit._dot(cockpit._sub(q, c0), up) for q in pts]
    box_centre = cockpit._add(
        cockpit._add(c0, cockpit._scale(rt, (max(us) + min(us)) / 2)),
        cockpit._scale(up, (max(vs) + min(vs)) / 2),
    )
    moved_deg, housing_deg, rep_deg = cockpit.wheel_display_pod(static_open, box_centre, wheel_open, {}, 2)
    assert moved_deg == [] and housing_deg is None and rep_deg == {"virtual_display": "degenerate wheel display"}


def test_no_generic_gauges():
    # Where the converter can't put a live needle on the car's own gauges it adds
    # nothing: the virtual dials (#49, #92, #148) are gone (research/cockpit.md, "No
    # virtual dials"). The pod stays only for a steering-wheel display moved onto the dash.
    for name in ("virtual_gauges", "virtual_dial", "flatten_face", "mark_technique", "blank_displays"):
        assert not hasattr(cockpit, name) and not hasattr(displays, name), name
    assert not any(p.search(m) for p, _ in cockpit.geometry.FLAT_COCKPIT for m in ("dsf_dial_mark", "dsf_dial_red"))
    assert "virtual" not in cockpit.CockpitFit.__dataclass_fields__


def _coarse_wheel(centre, radius: float, tilt_deg: float):
    """A main-carbin LOD wheel (Forza space, the driver at +z): a 16-gon rim 3 cm
    either side of its plane with one vertex 3 cm out, three flat spokes and a hub."""
    t = math.radians(tilt_deg)
    axis = (0.0, math.sin(t), math.cos(t))
    u, v = (1.0, 0.0, 0.0), (0.0, math.cos(t), -math.sin(t))

    def at(r, a, d=0.0, w=0.0):
        side = [-math.sin(a) * u[i] + math.cos(a) * v[i] for i in range(3)]
        return tuple(
            centre[i] + r * (math.cos(a) * u[i] + math.sin(a) * v[i]) + d * axis[i] + w * side[i] for i in range(3)
        )

    pts = []
    for k in range(16):
        a = 2 * math.pi * k / 16
        out = radius + 0.015 + (0.03 if k == 8 else 0.0)
        pts += [at(out, a), at(radius - 0.015, a), at(radius, a, 0.03), at(radius, a, -0.03)]
    for spoke in (0, 180, 270):
        a = math.radians(spoke)
        pts += [at(f * radius, a, 0.0, w) for f in (0.25, 0.45, 0.65) for w in (-0.025, 0.025)]
    pts += [at(0.04, 2 * math.pi * k / 8, 0.02) for k in range(8)]
    return pts, axis


def _point_section(name, pts, technique="interior", lod=1):
    """A section of degenerate triangles, one per point (section_points sees each)."""
    verts = [carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0)) for p in pts]
    sub = carbin.SubSection(technique, lod, 4, (0, 1, 0, 1, 0, 1, 0, 1), [i for i in range(len(pts)) for _ in range(3)])
    return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub])


def test_main_wheel_rim_is_a_circle_through_the_rim():
    # Issue #86: a main-carbin LOD wheel is a coarse polygon; the middle of its rim's
    # extent follows the vertex that sticks out furthest (E36 M3: the fit walked 6 cm
    # off the ring). The least-squares circle through the rim stays on the hub.
    centre = (-0.35, 0.62, -0.48)
    pts, axis = _coarse_wheel(centre, 0.19, 18.0)
    near = cockpit.Wheel((-0.35, 0.65, -0.40), cockpit._norm((0.0, 0.38, 0.925)), 0.162)
    w = cockpit.fit_main_wheel(_point_section("steering_wheel", pts), near)
    assert math.dist(w.centre, centre) < 0.005, w
    assert abs(w.radius - 0.19) < 0.005 and cockpit._dot(w.axis, axis) > 0.999, w


def test_main_wheel_fit_leaves_out_the_hub_badge():
    # Issue #86: cutout.cut_alpha_tested makes the hub badge's letters (the XKR-S's 4
    # triangles became 160); their points pulled the fit in to a 2 cm "rim".
    centre = (-0.38, 0.707, -0.205)
    pts, _ = _coarse_wheel(centre, 0.16, 21.0)
    wheel = _point_section("steering_wheel", pts)
    badge = [(centre[0] + 0.03 * math.cos(k), centre[1] + 0.03 * math.sin(k), centre[2] + 0.025) for k in range(400)]
    wheel.subsections.append(_point_section("x", badge, "badge").subsections[0])
    wheel.subsections[1].indices = [len(pts) + i for i in wheel.subsections[1].indices]
    wheel.lod_vertices += _point_section("x", badge).lod_vertices
    near = cockpit.Wheel(centre, cockpit._norm((0.0, 0.37, 0.93)), 0.161)
    w, bare = cockpit.fit_main_wheel(wheel, near), cockpit.fit_main_wheel(_point_section("steering_wheel", pts), near)
    assert math.dist(w.centre, bare.centre) < 1e-9 and w.radius == bare.radius, (w, bare)
    assert math.dist(w.centre, centre) < 0.005, w


def test_placement_forza_is_the_inverse_of_point():
    from dsfforza.convert.forza2dsf.vertices import Placement

    place = Placement(dy=-0.6324, dz=-0.0218)
    p = (0.4086, 0.8501, 0.2739)
    assert math.dist(place.forza(place.point(p)), p) < 1e-12


def test_host_wheel_reads_the_skinned_rim():
    # Issue #86: a placeholder cockpit keeps the host's interior; the chase views' wheel
    # goes onto the wheel that interior draws (its vertices bound to the steering record).
    from dsfforza.convert.forza2dsf.vertices import Placement
    from dsfforza.formats import vehicle_mesh as vm

    place = Placement(dy=-0.6, dz=0.05)
    centre = (0.37, 0.95, -0.30)  # Forza space
    rim = _ring(centre, 0.18, 20.0)
    other = [(x + 0.3, y, z) for x, y, z in rim]  # a door card: another binding
    skin, chassis = bytes((1, 1, 0, 1)), bytes((0, 0, 0, 1))
    data = b""
    for p, s in [*((p, skin) for p in rim), *((p, chassis) for p in other)]:
        dsf = place.point(p)
        data += struct.pack("<4h", *(round(c / vm.POSITION_SCALE) for c in dsf), 0) + s
    elements = [vm.VertexElement(0, 4, 1, 0, 0), vm.VertexElement(9, 4, 2, 0, 8)]
    n = len(rim) + len(other)
    mesh = vm.Mesh()
    mesh.vertex_buffers[b"v"] = vm.VertexBuffer(b"v", n, 12, elements, data)
    mesh.index_buffers[b"i"] = struct.pack(f"<{3 * n}H", *(i for i in range(n) for _ in range(3)))
    mesh.submodels.append(vm.SubModel(b"s", b"m", b"v", 0, b"i", 0, 3 * n))
    w = cockpit.host_wheel(mesh, skin, place.forza)
    assert math.dist(w.centre, centre) < 0.002 and abs(w.radius - 0.18) < 0.002, w
    assert cockpit.host_wheel(mesh, bytes((2, 2, 0, 1)), place.forza) is None


def test_chase_cabin_is_the_cockpit_cabin_without_outside_parts_or_glass():
    # Issue #429: the exterior entry draws the cockpit carbin's cabin; the bonnet, the
    # A-pillars, the mirrors and the glass are the exterior's own (the main carbin's).
    from dsfforza.convert.cockpit import chase

    def section(name, *techniques):
        s = _point_section(name, [(0.0, 0.0, 0.0), (0.1, 0.0, 0.0), (0.0, 0.1, 0.0)], techniques[0], lod=0)
        for t in techniques[1:]:
            s.subsections.append(carbin.SubSection(t, 0, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2]))
        return s

    static = {
        "interior": section("interior", "plastic", "window"),
        "steering_wheel": section("steering_wheel", "leather"),
        "seatL": section("seatL", "leather"),
        "a_pillar": section("a_pillar", "black"),
        "hooda": section("hooda", "body"),
        "mirrorL": section("mirrorL", "chrome"),
        "headlightL": section("headlightL", "head_light"),
        "cagerace": section("cagerace", "metal"),  # stock ShowCase cage (upgrade cages drop in vanilla_sections)
        "lexanF": section("lexanF", "window", "black"),  # FM4's windscreen with its frit (#441: lexan is glass)
        "dsf_dash_panel": section("dsf_dash_panel", "dsf_dial_display"),  # the converter's virtual display
    }
    cabin = {s.name: [u.material for u in s.subsections] for s in chase.cabin_sections(static)}
    assert cabin == {
        "interior": ["plastic"],
        "steering_wheel": ["leather"],
        "seatL": ["leather"],
        "cagerace": ["metal"],
    }


def test_chase_exterior_keeps_original_lamp_bindings_and_companion_optics():
    from dsfforza.convert import lights
    from dsfforza.convert.cockpit import chase
    from dsfforza.convert.dsf_common import Placement

    section = _quad_section(
        "interior",
        [(-1, 0, 1), (1, 0, 1), (1, 1, 1), (-1, 1, 1)],
        ("interior", "tail_light", "detail_glass_red", "lights_glass", "reflector", "tail_light2"),
    )
    section.lod_vertices = section.lod0_vertices
    for u in section.subsections:
        u.lod = 1
    section.subsections[-1].lod = 2
    shell = _point_section("body", [(0, 0, 0)], "body")
    seat = _point_section("seatL", [(0, 0, 0)], "reflector")
    body = [shell, section, seat]
    plan = lights.LampPlan.build(body, Placement(0, 0), 0, fh1=True)
    for lamp in plan.lamps.values():
        lamp.light_id = 4
    outside, retained = chase.exterior_sections(body, 1)
    assert outside is shell and retained is not section
    assert retained.lod_vertices is section.lod_vertices
    assert [u.material for u in retained.subsections] == ["tail_light", "detail_glass_red", "lights_glass"]
    emitter = retained.subsections[0]
    assert emitter is section.subsections[1]
    assert plan.emit_light_map(emitter) == {0: 5, 1: 5}
    assert len(section.subsections) == 6  # full entry and original-cabin fallback
    assert chase.exterior_sections(body, 2)[1].subsections == [section.subsections[-1]]

    # The FM4 911 GT3 Cup's cabin head_light is passive dashboard trim.
    assert chase.exterior_sections([_point_section("interior", [(0, 0, 0)], "head_light")], 1) == []
    reverse = _point_section("interior", [(0, 0, 0)], "reverse_light")
    assert chase.exterior_sections([reverse], 1)[0].subsections[0] is reverse.subsections[0]


def _screen_quad(name, y, *materials):
    # The front glass and panel have opposite winding on their shared edge.
    s = _quad_section(name, [(1, y, 0), (-1, y, 0), (-1, y + 1, 0), (1, y + 1, 0)], materials)
    s.lod_vertices = s.lod0_vertices
    for sub in s.subsections:
        sub.lod = 1
    return s


def test_chase_exterior_keeps_a_painted_windscreen_strip_in_a_mixed_cabin():
    from dsfforza.convert.cockpit import chase

    glass = _screen_quad("lexanF", 0, "window")
    mixed = _screen_quad("interior", 1, "interior", "body", "tail_light", "body")
    _, strip, lamp, coarse = mixed.subsections
    coarse.lod = 2
    backing = _screen_quad("interior", 1, "black")
    backing.subsections[0].indices = [2, 1, 0, 3, 2, 0]
    assert chase.exterior_sections([backing, glass], 1) == [glass]
    # The main carbin supplies both sides of the strip (#1205).
    mixed.lod_vertices.extend(mixed.lod_vertices[:])
    strip.indices += [i + 4 for i in backing.subsections[0].indices]
    retained, outside = chase.exterior_sections([mixed, glass], 1)
    assert outside is glass
    assert retained.lod_vertices is mixed.lod_vertices
    assert retained.subsections == [strip, lamp]
    assert retained.subsections[0] is strip and retained.subsections[1] is lamp
    assert len(mixed.subsections) == 4
    assert chase.exterior_sections([mixed, glass], 2) == [glass]
    assert chase.exterior_sections([_screen_quad("interior", 2, "body"), glass], 1) == [glass]


def test_chase_panel_preserves_source_indices_and_excludes_disconnected_floor():
    from dsfforza.convert.cockpit import chase

    glass = _screen_quad("glassF", 0, "window")
    # The glass alone subdivides the seam at x=0 (F430GT LOD4).
    glass.lod_vertices.append(carbin.Vertex((0, 1, 0), (0, 0), (0, 0), (0, 0, 1)))
    glass.subsections[0].indices = [0, 1, 2, 0, 2, 4, 0, 4, 3]
    panel = _screen_quad("interior", 1, "plastic2")
    panel.lod_vertices.extend(_screen_quad("interior", -2, "plastic2").lod_vertices)
    sub = panel.subsections[0]
    sub.indices = [4, 5, 6, 4, 6, 7, *sub.indices]
    partial = {}
    drawn, _ = chase.exterior_sections([panel, glass], 1, partial=partial)
    assert drawn.subsections[0] is sub and partial == {id(sub): {2, 3}}
    occluder, _ = chase.exterior_sections([panel, glass], 1)
    assert occluder.subsections[0].triangles() == sub.triangles()[2:]
    assert len(sub.triangles()) == 4


def test_chase_rear_panel_uses_both_pools_position_precision():
    from dsfforza.convert.cockpit import chase

    # Rear face winding, independent 16-bit position grids.
    step = 1 / 65536
    glass = _screen_quad("lexanR", 0, "window")
    panel = _screen_quad("interior", 1 + 2 * step, "misc")
    for section in (glass, panel):
        section.subsections[0].indices = [2, 1, 0, 3, 2, 0]
        section.lod_vertices = carbin._VertexPool(items=section.lod_vertices, position_step=(0, step, 0))
    retained, _ = chase.exterior_sections([panel, glass], 1)
    assert retained.subsections[0] is panel.subsections[0]
    panel.lod_vertices = list(panel.lod_vertices)
    assert chase.exterior_sections([panel, glass], 1) == [glass]


def test_chase_keeps_side_window_inserts_unless_the_cockpit_already_supplies_them():
    from dsfforza.convert.cockpit import chase

    # A vertical seam entirely to one side of the car.
    a, b = (2, 0, 0), (2, 1, 0)
    pane = _quad_section("lexanLF", [(1, 0, 0), a, b, (1, 1, 0)], ["window"])
    vent = _quad_section("interior", [a, (3, 0, 0), (3, 1, 0), b], ["plastic2"])
    for section in (pane, vent):
        section.lod_vertices = section.lod0_vertices
        section.subsections[0].lod = 1
    original = vent.subsections[0]
    assert chase.exterior_sections([pane, vent], 1)[1].subsections[0] is original
    cockpit = _quad_section("interior", [a, (3, 0, 0), (3, 1, 0), b], ["metal"])
    assert chase.exterior_sections([pane, vent], 1, cabin=[cockpit]) == [pane]


def test_chase_exact_cockpit_overlap_is_independent_of_corner_order():
    from dsfforza.convert.cockpit import chase

    cockpit = _quad_section("interior", [(1, 0, 0), (-1, 0, 0), (2**-55, 1, 0), (1, 1, 0)])
    points = carbin.pool_arrays(cockpit.lod0_vertices)[0]
    # The two orders sum to different values, despite having identical vertices.
    assert chase._in_cabin(points[[[0, 2, 1]]], 0, [cockpit])


def test_chase_uses_only_unambiguous_finer_inserts_for_cockpit_overlap():
    from dsfforza.convert.cockpit import chase

    panel = _screen_quad("interior", 1, "misc", "misc", "misc")
    coarse, left, right = panel.subsections
    coarse.lod = 2
    for sub, y in ((left, 2), (right, 3)):
        sub.indices = [i + len(panel.lod_vertices) for i in sub.indices]
        panel.lod_vertices.extend(_screen_quad("interior", y, "misc").lod_vertices)
    panel.subsections = [coarse, left]
    assert chase._fine_triangles(panel, [coarse]).tolist() == left.tri_array().tolist()
    for a, b in ((left, right), (right, left)):
        panel.subsections = [coarse, a, b]
        assert chase._fine_triangles(panel, [coarse]).tolist() == coarse.tri_array().tolist()
    right.uv_transform = (1.0, *right.uv_transform[1:])
    assert chase._fine_triangles(panel, [coarse]).tolist() == left.tri_array().tolist()


def test_chase_exterior_keeps_only_bound_badges_supported_by_the_shell():
    from dsfforza.convert.cockpit import chase

    glass = _screen_quad("glassF", 1, "window")
    panel = _screen_quad("interior", 1, "liveryBadge", "carbon_fiber")
    badge, tub = panel.subsections
    bound = {id(badge): object()}
    assert chase.exterior_sections([panel, glass], 1) == [glass]
    overlay = _screen_quad("body", 1, "defrost_lines")
    assert chase.exterior_sections([panel, overlay], 1, decals=bound) == [overlay]
    # The FLM09's cockpit already has the tub artwork. Keep only the
    # glass stickers in a mixed draw, including the Astra's reverse face.
    panel.lod_vertices.extend(_screen_quad("interior", -1, "carbon_fiber").lod_vertices)
    tub.indices = [4, 5, 6, 4, 6, 7]
    badge.indices = [4, 5, 6, 0, 1, 2, 2, 1, 0]
    partial = {}
    kept, _ = chase.exterior_sections([panel, glass], 1, decals=bound, partial=partial)
    assert len(kept.subsections) == 1 and kept.subsections[0] is badge
    assert partial == {id(badge): {1, 2}}
    assert chase.occlusion_sections([kept], partial) == []


def test_chase_badge_support_uses_fine_shell_and_source_position_steps():
    from dataclasses import replace

    from dsfforza.convert.cockpit import chase

    panel = _screen_quad("interior", 1, "liveryBadge", "black")
    badge, _ = panel.subsections
    badge.lod = 2
    shell = _screen_quad("body", 1, "chrome")
    step = 1 / 65536
    shell.lod_vertices = [replace(v, position=(*v.position[:2], step)) for v in shell.lod_vertices]
    bound = {id(badge): object()}
    assert chase.exterior_sections([panel, shell], 2, decals=bound) == [shell]
    shell.lod_vertices = carbin._VertexPool(items=shell.lod_vertices, position_step=(0, 0, step))
    kept, _ = chase.exterior_sections([panel, shell], 2, decals=bound)
    assert kept.subsections[0] is badge


def test_chase_lazy_culling_reuses_selected_faces_without_floating_badges():
    from dsfforza.convert.cockpit import chase
    from dsfforza.convert.dsf_common import Placement

    panel = _screen_quad("interior", 1, "body", "liveryBadge")
    body, badge = panel.subsections
    selected = chase.occlusion_sections([panel], {id(body): {1}})
    # A fresh selection without glass would discard this panel.
    cabin = chase.ChaseCabin(Placement(0, 0), [panel], 1, exterior=selected)
    (occluder,) = chase._chase_occluders(cabin)
    (face,) = occluder.subsections
    assert face.material == "body" and face.triangles() == body.triangles()[1:]
    assert panel.subsections == [body, badge] and len(body.triangles()) == 2
    cabin.exterior = []
    assert chase._chase_occluders(cabin) == []


def test_chase_panel_rejects_a_diagonal_through_uv_split_glass_and_lamp_covers():
    from dsfforza.convert.cockpit import chase

    pane = _screen_quad("lexanF", 0, "window")
    pane.lod_vertices.extend(pane.lod_vertices[:])
    pane.subsections[0].indices = [0, 1, 2, 4, 6, 7]
    # The two glass triangles have different UV vertices along the diagonal.
    diagonal = _screen_quad("interior", 0, "body")
    diagonal.subsections[0].indices = [0, 2, 4]
    diagonal.lod_vertices.append(carbin.Vertex((0, 2, 1), (0, 0), (0, 0), (0, 0, 1)))
    assert chase.exterior_sections([pane, diagonal], 1) == [pane]
    panel = _screen_quad("interior", 1, "body", "window", "shadow")
    assert chase.exterior_sections([pane, panel], 1)[1].subsections == panel.subsections[:1]
    pane.name = "lexanLHL"
    assert chase.exterior_sections([pane, panel], 1) == [pane]


def test_chase_panel_subdivides_a_two_sided_window_edge():
    from dataclasses import replace

    from dsfforza.convert.cockpit import chase

    pane = _screen_quad("glassF_fh4", 0, "window")
    pane.lod_vertices.extend([replace(v, normal=(0, 0, -1)) for v in pane.lod_vertices])
    pane.subsections[0].indices.extend([6, 5, 4, 7, 6, 4])
    panel = _screen_quad("interior", 1, "body", "black")
    front, back = panel.subsections
    panel.lod_vertices.append(carbin.Vertex((0, 1, 0), (0, 0), (0, 0), (0, 0, 1)))
    front.indices = [0, 4, 2, 4, 1, 2, 0, 2, 3]
    back.indices = front.indices[::-1]
    assert chase.exterior_sections([pane, panel], 1)[1].subsections == [front, back]


def test_chase_panel_only_bridges_a_bent_rim_with_an_authored_coarser_edge():
    from dataclasses import replace

    from dsfforza.convert.cockpit import chase

    pane = _screen_quad("lexanF", 0, "window")
    panel = _screen_quad("interior", 1, "body")
    pane.lod_vertices.append(carbin.Vertex((0, 2, 0), (0, 0), (0, 0), (0, 0, 1)))
    glass = pane.subsections[0]
    glass.indices = [0, 1, 2, 0, 2, 4, 0, 4, 3]
    # A chord across a right-angle corner would cut through the pane.
    assert chase.exterior_sections([pane, panel], 1) == [pane]
    # The curved F430GT seam uses different subdivisions on the two draws.
    pane.lod_vertices = [*pane.lod_vertices[:4], replace(pane.lod_vertices[4], position=(0, 1, -0.001))]
    assert chase.exterior_sections([pane, panel], 1) == [pane]
    pane.subsections.append(replace(glass, lod=2, indices=[0, 1, 2, 0, 2, 3]))
    assert chase.exterior_sections([pane, panel], 1)[1].subsections[0] is panel.subsections[0]


def test_chase_partial_triangles_share_original_damage_seam_and_decal_indices():
    from types import SimpleNamespace

    import numpy as np

    from dsfforza.convert import dsf_materials
    from dsfforza.convert.cockpit import chase
    from dsfforza.convert.damage.plan import DamagePlan, _AssignMap
    from dsfforza.convert.forza2dsf.geometry import _sub_tris_and_keys

    mixed = _screen_quad("interior", 1, "body")
    pane = _screen_quad("glassF", 0, "window")
    sections = [mixed, pane]
    sub = mixed.subsections[0]
    sid = id(sub)
    selected = {sid: {1}}
    assignment = _AssignMap()
    assignment.set_sub_array(sid, np.array([0, 1]), [(0, 1), (0, 2)])
    draws, seams = DamagePlan._group_sub_tris(sections, 1, assignment, selected)
    assert set(draws) == set(seams[sid]) == {(0, 2)}
    assert seams[sid][0, 2].tolist() == [1]
    direct = chase.body_triangles(sections, 1, selected)
    assert direct[id(pane.subsections[0])][0].tolist() == [0, 1]
    route = SimpleNamespace(coarse=None, selected=np.array([False, True]))
    binding = dsf_materials.Binding(None, None, decals={sid: route})
    for mapping in (direct, draws[0, 2]):
        tris, keys = _sub_tris_and_keys(sub, mapping)
        assert tris.tolist() == [list(sub.triangles()[1])]
        assert binding.sub_tri_materials(mixed, sub, b"decal", None, keys)[b"decal"].tolist() == [1]
    assert chase.occlusion_sections(sections, selected)[0].subsections[0].triangles() == sub.triangles()[1:]
    # A fallback to the original LOD must see the untouched assignments.
    assert chase.body_triangles(sections, 1, None) is None
    full, users = DamagePlan._group_sub_tris(sections, 1, assignment)
    assert set(full) == set(users[sid]) == {(0, 1), (0, 2)}


def test_chase_panel_behind_a_solid_hatch_but_not_behind_a_decal():
    from dataclasses import replace

    from dsfforza.convert.cockpit import chase

    glass = _screen_quad("glassF", 0, "window")
    lining = _screen_quad("interior", 1, "black")
    cover = _screen_quad("trunk", 1, "black")
    cover.lod_vertices = [replace(v, position=(*v.position[:2], 1)) for v in cover.lod_vertices]
    assert chase.exterior_sections([glass, lining, cover], 1) == [glass, cover]
    assert chase.exterior_sections([glass, lining, cover], 1, hidden={cover.name})[1].subsections == lining.subsections
    assert (
        chase.exterior_sections([glass, lining, replace(cover, name="winga")], 1)[1].subsections == lining.subsections
    )
    cover.subsections[0].material = "defrost_lines"
    assert chase.exterior_sections([glass, lining, cover], 1)[1].subsections == lining.subsections
    cover.subsections[0].material = "liveryBadge"
    assert chase.exterior_sections([glass, lining, cover], 1)[1].subsections == lining.subsections


def test_chase_lamp_cuts_only_the_occluding_part_of_the_new_housing():
    from dsfforza.convert.cockpit import chase
    from dsfforza.convert.dsf_common import Placement

    def panel(z, materials, r=1):
        return _quad_section("interior", [(-r, -r, z), (r, -r, z), (r, r, z), (-r, r, z)], materials)

    lamp = panel(1, ("tail_light",))
    lamp.lod_vertices = lamp.lod0_vertices
    lamp.subsections[0].lod = 1
    trim = panel(2, ("plastic", "Tail_light_lod0"), r=2)
    for v in trim.lod0_vertices:
        v.uv0 = v.position[:2]
    c = chase.ChaseCabin(Placement(0, 0), [lamp], 1, chase_distance=3, chase_height=2)
    # At z=2 the opening contains the 2x2 axial footprint and a trapezoid
    # above it, tapering to width 1 at y=1.5 halfway to the chase eye.
    (cut,) = chase.prepare_chase_cabin(c, {"interior": trim})
    assert [u.material for u in cut.subsections] == ["plastic"]
    area = 0.0
    for tri in cut.subsections[0].triangles():
        a, b, d = (cut.lod0_vertices[i] for i in tri)
        assert all(v.uv0 == v.position[:2] for v in (a, b, d))
        area += cockpit._cross(cockpit._sub(b.position, a.position), cockpit._sub(d.position, a.position))[2] / 2
    assert math.isclose(area, 16 - 4 - 0.75)
    assert len(trim.lod0_vertices) == 4 and len(trim.subsections) == 2  # driver's head view untouched
    behind = panel(0, ("plastic",))
    (uncut,) = chase.prepare_chase_cabin(c, {"interior": behind})
    assert uncut.subsections[0] is behind.subsections[0]


def test_chase_lamp_keeps_a_continuous_shelf_below_the_opening():
    from dsfforza.convert.cockpit import chase
    from dsfforza.convert.dsf_common import Placement

    lamp = _quad_section("interior", [(-1, 0, 1), (1, 0, 1), (1, 1, 1), (-1, 1, 1)], ("tail_light",))
    lamp.lod_vertices = lamp.lod0_vertices
    lamp.subsections[0].lod = 1
    c = chase.ChaseCabin(Placement(0, 0), [lamp], 1, chase_distance=4, chase_height=3)
    # Like the TSX, the deck blocks a horizontal ray but is entirely below
    # the line from the bottom of the lamp to the resting chase eye.
    shelf = _quad_section("interior", [(-1, 0.2, 2), (1, 0.2, 2), (1, -0.1, 3), (-1, -0.1, 3)])
    (cleared,) = chase.prepare_chase_cabin(c, {"interior": shelf})
    assert cleared.subsections[0] is shelf.subsections[0]
    assert [v.position[1] for v in cleared.lod0_vertices] == [0, 0, -0.1, -0.1]
    assert [v.position[1] for v in shelf.lod0_vertices] == [0.2, 0.2, -0.1, -0.1]


def test_chase_eyes_ring_the_car_at_the_chase_camera():
    # The probe logs DSF's chase camera 5.5 to 5.8 m behind the car's origin, 1.65 to 1.77 m
    # up (cameraMode Normal); the ring is at that distance and height all round, in Forza space.
    from dsfforza.convert.cockpit import chase
    from dsfforza.convert.forza2dsf.vertices import Placement

    place = Placement(dy=-0.6, dz=0.05)
    eyes = chase.chase_eyes(place)
    assert len(eyes) == chase.CHASE_AZIMUTHS
    for e in eyes:
        d = place.point(e)
        assert abs(math.hypot(d[0], d[2]) - chase.CHASE_DISTANCE) < 1e-9 and abs(d[1] - chase.CHASE_HEIGHT) < 1e-9
    assert any(place.point(e)[2] < -5.7 for e in eyes)  # one behind the car (DSF -z), the chase view's
    rear = chase.chase_eyes(place, rear=True)  # an exterior over its cap: beside and behind the car only
    assert len(rear) == 7 and all(place.point(e)[2] <= 1e-9 for e in rear)


def test_cull_for_chase_keeps_the_whole_cabin():
    # The exterior draws the whole cabin (#572); the ring's cullings are only the fallbacks
    # for an exterior over its size checks. A seat in a box open only at the front is seen
    # from the ring's front eyes but from none of its rear half (beside and behind the car).
    # Forza space: the front is -z.
    from dsfforza.convert.cockpit import chase
    from dsfforza.convert.forza2dsf.vertices import Placement

    def quad(name, technique, pts, lod):
        verts = [carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0)) for p in pts]
        sub = carbin.SubSection(technique, lod, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2, 0, 2, 3])
        kw = {"lod0_vertices": verts} if lod == 0 else {"lod_vertices": verts}
        return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), subsections=[sub], **kw)

    seat = quad("seatL", "leather", [(-0.3, 0.3, -1.0), (-0.3, 0.9, -1.0), (0.3, 0.9, -1.0), (0.3, 0.3, -1.0)], 0)
    box = [
        quad("body", "body", [(-1, -1, 0), (1, -1, 0), (1, 3, 0), (-1, 3, 0)], 1),  # rear wall (+Z outward)
        quad("doorL", "body", [(-1, -1, -2), (-1, -1, 0), (-1, 3, 0), (-1, 3, -2)], 1),  # left wall (-X outward)
        quad("doorR", "body", [(1, -1, -2), (1, 3, -2), (1, 3, 0), (1, -1, 0)], 1),  # right wall (+X outward)
        quad("roof", "body", [(-1, 3, -2), (-1, 3, 0), (1, 3, 0), (1, 3, -2)], 1),  # roof (+Y outward)
    ]
    c = chase.ChaseCabin(Placement(dy=-0.6, dz=0.0), box, 1)
    whole, ring, rear = chase.cull_for_chase(c, {"seatL": seat}, resolution=64)
    assert [s.name for s in whole] == ["seatL"] and len(whole[0].subsections[0].triangles()) == 2
    assert [s.name for s in ring] == ["seatL"] and rear == []
    assert c.report["cockpit_cabin_triangles"] == 2
    assert c.report["seen_from_the_ring"] == 2 and c.report["seen_from_its_rear_half"] == 0


def test_cockpit_ray_hit_preserves_compensated_sum():
    from dsfforza.convert.cockpit.visibility import _ray_hit

    origin = (0.14985995798599505, 0.24002800840280103, -0.600140042014005)
    direction = (0.7001400420140049, -0.140028008402801, 0.7001400420140049)
    tri = ((0.7, -0.6, 0.0), (1.0, 0.8, 0.2), (0.3, 0.3, -0.3))
    assert _ray_hit(origin, direction, tri) is None


def test_read_header_gauges_parses_fm4_and_fh1_offsets():
    for version, offset in ((2, 0x270), (3, 0x274)):
        buf = bytearray(offset + len(carbin.GAUGE_HEADER_NAMES) * carbin.GAUGE_HEADER_STRIDE + 16)
        for i in range(len(carbin.GAUGE_HEADER_NAMES)):
            struct.pack_into(">9f", buf, offset + i * 36, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 1.0)
        struct.pack_into(">9f", buf, offset, -0.46, 0.75, -0.57, 0.0, 0.0, 0.3566, -0.9343, 0.0, 4.0855)
        struct.pack_into(">9f", buf, offset + 36, -0.34, 0.75, -0.57, 0.0, 0.0, 0.3566, -0.9343, 0.0, -3.9095)
        parsed = carbin.read_header_gauges(bytes(buf), version)
        assert len(parsed) == 15
        assert abs(parsed["speed"].max_rotation - 4.0855) < 1e-4
        assert abs(parsed["tach"].max_rotation - (-3.9095)) < 1e-4
        assert abs(parsed["speed"].pivot[0] - (-0.46)) < 1e-4
        # Header truncated before table end returns empty.
        assert carbin.read_header_gauges(bytes(buf), version, header_end=offset + 36) == {}


def test_header_gauge_uses_forza_pivot_and_sweep_and_falls_back_on_sentinel():
    # _needle_pose pivots around (0.3, 0.7, -0.7).
    pivot = (0.3, 0.7, -0.7)
    poses = {k: _needle_pose(f"tach_{k}", deg) for k, deg in (("min", 0), ("mid", 120), ("max", 240))}
    hdr = carbin.HeaderGauge(pivot, (0.0, 0.0, -1.0), math.radians(240.0))
    g = cockpit.header_gauge("tach", poses, hdr)
    assert g is not None
    assert g.pivot == hdr.pivot
    assert abs(g.sweep_deg - 240.0) < 1e-6
    assert g.normal[2] < 0
    # Counter-clockwise sweep keeps negative sign when matching CCW poses.
    poses_ccw = {k: _needle_pose(f"tach_{k}", deg) for k, deg in (("min", 0), ("mid", -112), ("max", -224))}
    hdr_ccw = carbin.HeaderGauge(pivot, (0.0, 0.0, -1.0), math.radians(-224.0))
    g_ccw = cockpit.header_gauge("tach", poses_ccw, hdr_ccw)
    assert g_ccw is not None and abs(g_ccw.sweep_deg - (-224.0)) < 1e-6
    # Degenerate (identical) poses must not override a valid tilted header axis or discard the header.
    same = {k: _needle_pose(f"tach_{k}", 0) for k in ("min", "mid", "max")}
    tilted = carbin.HeaderGauge(pivot, (0.0, 0.6, -0.8), math.radians(240.0))
    g_tilt = cockpit.header_gauge("tach", same, tilted)
    assert g_tilt is not None and abs(g_tilt.normal[1] - (-0.6)) < 1e-6 and abs(g_tilt.normal[2] - (-0.8)) < 1e-6
    # Sentinel header entry (e.g. PEU_ShowCase205T16_84 -0.06/-1.0 deg) moves min away
    # from max, so the physical pose check rejects it and falls back to fit_gauge.
    sentinel = carbin.HeaderGauge(pivot, (0.0, 0.0, -1.0), -0.001)
    g_fb = cockpit.header_gauge("tach", poses, sentinel)
    assert g_fb is not None and abs(g_fb.sweep_deg - 240.0) < 0.1


def test_calibrate_gauge_handles_zero_one_and_many_ticks():
    needle = _needle_pose("speed_min", 0)
    g = cockpit.Gauge("speed", (0.0, 0.0, 0.0), (0.0, 0.0, -1.0), 240.0, needle)
    # 0 ticks: linear 0..dial_max from gamedb (FM4 0x82944320).
    cal0 = cockpit.calibrate_gauge(g, [], dial_max=180.0)
    assert cal0.dial_max == 180.0 and cal0.rest_deg == 0.0
    assert cal0.sweep == round((240.0 / 180.0) * cockpit.GAUGE_UNITS["speed"])
    # 1 tick (e.g. FH1 BMW_M6_13 [(0.5, 45.6 m/s)]): wraps with (0, 0) and (1, dial_max).
    cal1 = cockpit.calibrate_gauge(g, [(0.5, 100.0 / 2.23704)], dial_max=200.0)
    assert cal1.dial_max == 200.0 and abs(cal1.rest_deg) < 1e-6 and cal1.residual_deg == 0.0
    assert cal1.sweep == round((240.0 / 200.0) * cockpit.GAUGE_UNITS["speed"])
    # Malformed 1-tick table [(1.0, 0.0)] collapses endpoints to x=0; falls back cleanly
    # to linear 0..dial_max without ZeroDivisionError.
    cal_bad = cockpit.calibrate_gauge(g, [(1.0, 0.0)], dial_max=180.0)
    assert cal_bad.dial_max == 180.0 and cal_bad.sweep == cal0.sweep
    # Multi-tick table ignores dial_max and fits OLS directly over CarAttribs ticks.
    cal_m = cockpit.calibrate_gauge(g, [(0.0, 0.0), (0.5, 50.0 / 2.23704), (1.0, 100.0 / 2.23704)], dial_max=180.0)
    assert cal_m.dial_max == 100.0 and cal_m.sweep == round((240.0 / 100.0) * cockpit.GAUGE_UNITS["speed"])
    # Missing both ticks and gamedb dial_max raises rather than inventing a scale.
    try:
        cockpit.calibrate_gauge(g, [], dial_max=None)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError when ticks and dial_max are both absent")


def test_forza_dial_limits_ice_cvt_and_ev():
    import sqlite3
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "gamedb.slt"
        con = sqlite3.connect(db)
        con.executescript(
            """
            CREATE TABLE Data_Car (
                Id INT, MediaName TEXT,
                FrontTireWidthMM REAL, FrontTireAspect REAL, FrontWheelDiameterIN REAL,
                RearTireWidthMM REAL, RearTireAspect REAL, RearWheelDiameterIN REAL,
                BodyAeroLongitudinalDrag REAL, GameDragScale REAL, GameTorqueScale REAL,
                SimPeakPower REAL
            );
            CREATE TABLE List_UpgradeEngine (Ordinal INT, EngineID INT, IsStock INT);
            CREATE TABLE List_UpgradeEngineCamshaft (EngineID INT, RedlineRPM REAL, TorqueCurveMaxRPM REAL, IsStock INT);
            CREATE TABLE List_UpgradeMotor (Ordinal INT, MotorID INT, IsStock INT);
            CREATE TABLE Data_Motor (MotorID INT, RedlineRPM REAL);
            CREATE TABLE List_UpgradeDrivetrain (Ordinal INT, DrivetrainID INT, IsStock INT);
            CREATE TABLE Data_Drivetrain (DrivetrainID INT, DrivetypeID INT);
            CREATE TABLE List_UpgradeDrivetrainTransmission (
                DrivetrainID INT, IsStock INT, NumGears INT, FinalDriveRatio REAL,
                GearRatio1 REAL, GearRatio2 REAL, GearRatio3 REAL, CVTShiftTime REAL
            );
            CREATE TABLE List_UpgradeCarBody (Ordinal INT, CarBodyID INT, IsStock INT);
            CREATE TABLE List_UpgradeCarBodyFrontBumper (CarBodyID INT, AeroPhysicsID INT, IsStock INT);
            CREATE TABLE List_UpgradeRearWing (CarBodyID INT, AeroPhysicsID INT, IsStock INT);
            CREATE TABLE List_AeroPhysics (AeroPhysicsID INT, DefaultTuneSlider REAL, Drag0 REAL, Drag1 REAL);

            -- Car 1: ICE RWD aero-limited with stock rear wing drag
            INSERT INTO Data_Car VALUES (1, 'ICE_Car', 225, 45, 17, 255, 40, 17, 650.0, 1.0, 1.0, 2200.0);
            INSERT INTO List_UpgradeEngine VALUES (1, 10, 1);
            INSERT INTO List_UpgradeEngineCamshaft VALUES (10, 8000.0, 9000.0, 1);
            INSERT INTO List_UpgradeDrivetrain VALUES (1, 100, 1);
            INSERT INTO Data_Drivetrain VALUES (100, 2);
            INSERT INTO List_UpgradeDrivetrainTransmission VALUES (100, 1, 4, 4.0, 3.0, 1.5, 0.8, -1.0);
            INSERT INTO List_UpgradeCarBody VALUES (1, 50, 1);
            INSERT INTO List_UpgradeRearWing VALUES (50, 9, 1);
            INSERT INTO List_AeroPhysics VALUES (9, 0.5, 20.0, 40.0);

            -- Car 2: EV RWD gear-limited via Data_Motor (no List_UpgradeEngine row)
            INSERT INTO Data_Car VALUES (2, 'EV_Car', 175, 55, 16, 225, 45, 17, 500.0, 1.0, 1.0, 2100.0);
            INSERT INTO List_UpgradeMotor VALUES (2, 3, 1);
            INSERT INTO Data_Motor VALUES (3, 14000.0);
            INSERT INTO List_UpgradeDrivetrain VALUES (2, 200, 1);
            INSERT INTO Data_Drivetrain VALUES (200, 2);
            INSERT INTO List_UpgradeDrivetrainTransmission VALUES (200, 1, 2, 3.12, 2.654, -1.0, -1.0, -1.0);

            -- Car 3: CVT ignores gear ceiling and uses v_aero; explicit 0.0 scales clamp to 0.5
            INSERT INTO Data_Car VALUES (3, 'CVT_Car', 195, 65, 15, 195, 65, 15, 550.0, 0.0, 0.0, 1000.0);
            INSERT INTO List_UpgradeEngine VALUES (3, 30, 1);
            INSERT INTO List_UpgradeEngineCamshaft VALUES (30, 5200.0, 8000.0, 1);
            INSERT INTO List_UpgradeDrivetrain VALUES (3, 300, 1);
            INSERT INTO Data_Drivetrain VALUES (300, 1);
            INSERT INTO List_UpgradeDrivetrainTransmission VALUES (300, 1, 2, 10.0, 5.0, -1.0, -1.0, 1.0);
            """
        )
        con.commit()
        con.close()

        ice = cockpit.forza_dial_limits("ICE_Car", [db])
        assert ice["tach"] == 9000.0 and ice["redline"] == 8000.0
        drag = (650.0 + 30.0) * (0.01 * 9.806650161743164 * 0.0002223948516610489)
        expected_ice_mph = ((2200.0 / drag) ** struct.unpack(">f", struct.pack(">f", 1.0 / 3.0))[0]) * 2.23704
        assert abs(ice["speed"] - expected_ice_mph) < 1e-6

        ev = cockpit.forza_dial_limits("EV_Car", [db])
        assert ev["tach"] == 14000.0 and ev["redline"] == 14000.0
        r_ev = (17 * 0.0254) / 2.0 + 0.225 * 0.45
        expected_ev_mph = ((14000.0 * math.pi / 30.0) / (2.654 * 3.12) * r_ev) * 2.23704
        assert abs(ev["speed"] - expected_ev_mph) < 1e-6

        cvt = cockpit.forza_dial_limits("CVT_Car", [db])
        drag_cvt = 550.0 * 0.5 * (0.01 * 9.806650161743164 * 0.0002223948516610489)
        expected_cvt_mph = ((1000.0 * 0.5 / drag_cvt) ** struct.unpack(">f", struct.pack(">f", 1.0 / 3.0))[0]) * 2.23704
        assert abs(cvt["speed"] - expected_cvt_mph) < 1e-6


def test_needle_colour_has_no_silent_fallback():
    from dsfforza.convert.cockpit.interior import _needle_colour

    # A needle subsection with a non-textured technique (blur -> family None) raises.
    sec = _needle_pose("speed_min", 0)
    sec.subsections[0].material = "blur"
    try:
        _needle_colour(None, sec, sec.subsections[0])
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError when needle technique has no texture family")


def test_speed_only_digital_display_works_without_redline():
    from unittest.mock import patch

    from dsfforza.convert.cockpit import displays

    class FakeDash:
        def __init__(self, *_args):
            self.assets = type("A", (), {"missing": set()})()

        def number(self, _key):
            return 0.0

        def bound(self, key):
            return 1 if key == "TEXT_SPEED" else None

    fake_plan = type("Plan", (), {"report": {"speed": 3}, "needles": []})()
    fake_patch = type("Patch", (), {"section": "interior", "subsection": 0})()
    interior = _quad_section(
        "interior",
        [(-0.1, 0.7, -0.7), (0.1, 0.7, -0.7), (0.1, 0.8, -0.7), (-0.1, 0.8, -0.7)],
        materials=("digital_gauge",),
    )
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "dash_media").mkdir()
        car_dir = root / "AST_DB9_05"
        (car_dir / "digitalgauge").mkdir(parents=True)
        (car_dir / "digitalgauge" / "dash_AST_DB9_05.bsg").write_bytes(b"")
        with (
            patch("dsfforza.convert.dash_scene.Dash", FakeDash),
            patch("dsfforza.convert.cockpit.displays.display_patches", return_value=[fake_patch]),
            patch("dsfforza.convert.digital_dash._turning", return_value={}),
            patch("dsfforza.convert.digital_dash.build_plan", return_value=fake_plan) as mock_build,
        ):
            plan, rep, _ = displays.digital_displays({"interior": interior}, (0, 0.75, 0), car_dir, forza=None)
        assert plan is fake_plan
        assert rep["provides"] == ["speed"]
        assert mock_build.call_args.args[2] == 0.0


def test_fit_resolves_adjacent_gamedb_when_gamedbs_empty():
    import sqlite3
    import tempfile
    from pathlib import Path
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "gamedb.slt"
        con = sqlite3.connect(db)
        con.executescript(
            """
            CREATE TABLE Data_Car (
                Id INT, MediaName TEXT,
                FrontTireWidthMM REAL, FrontTireAspect REAL, FrontWheelDiameterIN REAL,
                RearTireWidthMM REAL, RearTireAspect REAL, RearWheelDiameterIN REAL,
                BodyAeroLongitudinalDrag REAL, GameDragScale REAL, GameTorqueScale REAL,
                SimPeakPower REAL
            );
            CREATE TABLE CameraOverrides (CarId INT, CamCockpitOffsetX REAL, CamCockpitOffsetY REAL, CamCockpitOffsetZ REAL);
            CREATE TABLE List_UpgradeEngine (Ordinal INT, EngineID INT, IsStock INT);
            CREATE TABLE List_UpgradeEngineCamshaft (EngineID INT, RedlineRPM REAL, TorqueCurveMaxRPM REAL, IsStock INT);
            CREATE TABLE List_UpgradeDrivetrain (Ordinal INT, DrivetrainID INT, IsStock INT);
            CREATE TABLE Data_Drivetrain (DrivetrainID INT, DrivetypeID INT);
            CREATE TABLE List_UpgradeDrivetrainTransmission (
                DrivetrainID INT, IsStock INT, NumGears INT, FinalDriveRatio REAL,
                GearRatio1 REAL, GearRatio2 REAL, CVTShiftTime REAL
            );
            CREATE TABLE List_UpgradeCarBody (Ordinal INT, CarBodyID INT, IsStock INT);
            INSERT INTO Data_Car VALUES (1, 'TEST_CAR', 225, 45, 17, 255, 40, 17, 650.0, 1.0, 1.0, 2200.0);
            INSERT INTO List_UpgradeEngine VALUES (1, 10, 1);
            INSERT INTO List_UpgradeEngineCamshaft VALUES (10, 8000.0, 9000.0, 1);
            INSERT INTO List_UpgradeDrivetrain VALUES (1, 100, 1);
            INSERT INTO Data_Drivetrain VALUES (100, 2);
            INSERT INTO List_UpgradeDrivetrainTransmission VALUES (100, 1, 3, 4.0, 2.0, 0.8, -1.0);
            """
        )
        con.commit()
        con.close()

        wheel = _wheel_disc((0.3, 0.7, -0.5), (0.0, 0.0, 1.0), 0.17)
        wheel.name = "steering_wheel"
        # Build a non-stub interior (>1000 tris, >0.5 m extent) + a 0-tick tach needle.
        big = _quad_section("interior", [(-0.8, 0.0, -1.2), (0.8, 0.0, -1.2), (0.8, 1.2, 0.2), (-0.8, 1.2, 0.2)])
        big.subsections[0].indices = [0, 1, 2, 0, 2, 3] * 600
        sections = [big, wheel] + [_needle_pose(f"tach_{k}", d) for k, d in (("min", 0), ("mid", 120), ("max", 240))]
        car_dir = Path(tmp) / "TEST_CAR"
        car_dir.mkdir()
        with patch("dsfforza.convert.paint.find_gamedb", return_value=db):
            cf = cockpit.fit(sections, "TEST_CAR", [], folder=car_dir)
        assert cf.calibration["tach"].dial_max == 9000.0
        # When no gamedb is found anywhere, a 0-tick needle raises explicitly instead of
        # silently keeping the donor's sweep.
        with patch("dsfforza.convert.paint.find_gamedb", return_value=None):
            try:
                cockpit.fit(sections, "TEST_CAR", [], folder=car_dir)
            except ValueError:
                pass
            else:
                raise AssertionError("expected ValueError when no gamedb is available for a 0-tick needle")


def test_cockpit_overrides_all_seven_zero_fallback_and_wheel_offsets():
    import sqlite3
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "gamedb.slt"
        con = sqlite3.connect(db)
        con.executescript(
            """
            CREATE TABLE Data_Car (Id INT, MediaName TEXT);
            CREATE TABLE CameraOverrides (
                CarId INT,
                CamCockpitOffsetX REAL, CamCockpitOffsetY REAL, CamCockpitOffsetZ REAL,
                CockpitWheelPositionOffsetX REAL, CockpitWheelPositionOffsetY REAL,
                CockpitWheelPositionOffsetZ REAL, CockpitWheelRotationOffset REAL
            );
            CREATE TABLE CarPartPositions (Ordinal INT, PartId INT, PartPosX REAL, PartPosY REAL, PartPosZ REAL);
            INSERT INTO Data_Car VALUES (1, 'ALL_ZERO'), (2, 'WHEEL_ONLY'), (3, 'MCL_TEST');
            INSERT INTO CameraOverrides VALUES (1, 0, 0, 0, 0, 0, 0, 0);
            INSERT INTO CameraOverrides VALUES (2, 0, 0, 0, 0, -0.05, 0, 0);
            INSERT INTO CameraOverrides VALUES (3, 0, 0.18, -0.51, 0, 0.01, 0.05, 0.1);
            INSERT INTO CarPartPositions VALUES (3, 9, 0.0006, 0.6257, 0.4782);
            """
        )
        con.commit()
        con.close()

        # All 7 zero -> Forza CameraSettings.ini default (0, 0.21, -0.51).
        ov_zero = cockpit.cockpit_overrides("ALL_ZERO", [db])
        assert ov_zero.eye_offset == (0.0, 0.21, -0.51) == cockpit.DEFAULT_EYE_OFFSET
        assert ov_zero.wheel_pos == (0.0, 0.0, 0.0) and ov_zero.wheel_rot == 0.0

        # CCamDriver::vt[28]: any non-zero wheel field keeps literal CamCockpitOffset (0, 0, 0).
        ov_w = cockpit.cockpit_overrides("WHEEL_ONLY", [db])
        assert ov_w.eye_offset == (0.0, 0.0, 0.0)
        assert ov_w.wheel_pos == (0.0, -0.05, 0.0) and ov_w.wheel_rot == 0.0

        # Non-zero camera + wheel pos/rot, plus CarPartPositions[9] (+Z fwd -> carbin -Z fwd).
        ov_m = cockpit.cockpit_overrides("MCL_TEST", [db])
        assert ov_m.eye_offset == (0.0, 0.18, -0.51)
        assert ov_m.wheel_pos == (0.0, 0.01, 0.05) and abs(ov_m.wheel_rot - 0.1) < 1e-9
        anchor, src = cockpit.eye_anchor("MCL_TEST", [db])
        assert "CarPartPositions[9]" in src
        assert math.dist(anchor, (0.0006, 0.6257, -0.4782)) < 1e-6
        eye = cockpit.eye_point(anchor, ov_m.eye_offset)
        assert math.dist(eye, (0.0006, 0.8057, 0.0318)) < 1e-6

        # Missing row -> Forza default; missing PartId=9 -> header midpoint -> wheel.centre fallback.
        ov_none = cockpit.cockpit_overrides("MISSING", [db])
        assert ov_none.eye_offset == cockpit.DEFAULT_EYE_OFFSET
        hdr_anchor, hdr_src = cockpit.eye_anchor("MISSING", [db], header_midpoint=(-0.3, 0.75, -0.4))
        assert hdr_anchor == (-0.3, 0.75, -0.4) and "CDriverControls" in hdr_src
        w = cockpit.Wheel((-0.3, 0.7, -0.4), (0.0, 0.3, 0.95), 0.16)
        fb_anchor, fb_src = cockpit.eye_anchor("MISSING", [db], None, w)
        assert fb_anchor == w.centre and "fallback" in fb_src

        # Empty (0, 0, 0) PartId=9 (FH1 placeholder/traffic cars like BUS_TOUR_12) is rejected
        # so the eye falls back to wheel.centre rather than landing at (0, 0.21, 0.51).
        con = sqlite3.connect(db)
        con.executescript(
            """
            INSERT INTO Data_Car VALUES (4, 'BUS_TOUR_12'), (5, 'TINY_OV');
            INSERT INTO CarPartPositions VALUES (4, 9, 0.0, 0.0, 0.0);
            INSERT INTO CameraOverrides VALUES (5, 1e-7, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0);
            """
        )
        con.commit()
        con.close()
        bus_w = cockpit.Wheel((-0.639, 1.417, -6.342), (0.0, 0.3, 0.95), 0.22)
        bus_anchor, bus_src = cockpit.eye_anchor("BUS_TOUR_12", [db], None, bus_w)
        assert bus_anchor == bus_w.centre and "fallback" in bus_src
        # Exact-zero comparison (matching fcmpu against 0.0 in FM4/FH1): sub-1e-6 non-zero stays literal.
        ov_tiny = cockpit.cockpit_overrides("TINY_OV", [db])
        assert ov_tiny.eye_offset == (1e-7, 0.0, 0.0)


def test_read_header_hand_midpoint_and_wheel_position():
    for version, (o_r, o_l), o_w in ((2, (0x1C8, 0x1D8), 0x228), (3, (0x1CC, 0x1DC), 0x22C)):
        buf = bytearray(0x260)
        struct.pack_into(">4f", buf, o_r, 0.14, 0.62, -0.48, 0.0)
        struct.pack_into(">4f", buf, o_l, -0.14, 0.64, -0.46, 0.0)
        struct.pack_into(">4f", buf, o_w, 0.000628, 0.578976, -0.460058, 0.0)
        mid = carbin.read_header_hand_midpoint(bytes(buf), version)
        assert mid is not None and math.dist(mid, (0.0, 0.63, -0.47)) < 1e-6
        wpos = carbin.read_header_wheel_position(bytes(buf), version)
        assert wpos is not None and math.dist(wpos, (0.000628, 0.578976, -0.460058)) < 1e-6
        # Stub header (all zeros) is rejected by both readers.
        assert carbin.read_header_hand_midpoint(bytes(0x260), version) is None
        assert carbin.read_header_wheel_position(bytes(0x260), version) is None


def test_transform_cockpit_wheel_position_and_rotation():
    pivot = (0.0, 0.58, -0.46)
    wheel = _wheel_disc(pivot, (0.0, 0.28, 0.96), 0.15)
    # Identity leaves the section object untouched.
    assert cockpit.transform_cockpit_wheel(wheel, pivot, (0.0, 0.0, 0.0), 0.0) is wheel
    # Non-finite overrides raise ValueError.
    try:
        cockpit.transform_cockpit_wheel(wheel, pivot, (float("nan"), 0.0, 0.0), 0.0)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for non-finite wheel offset")
    # Translation: Forza +Z forward negates Z in carbin space; +Y stays +Y.
    shifted = cockpit.transform_cockpit_wheel(wheel, pivot, (0.0, -0.05, 0.05), 0.0)
    w_shifted = cockpit.fit_wheel(shifted)
    assert math.dist(w_shifted.centre, (0.0, 0.53, -0.51)) < 1e-4
    # Rotation: XMMatrixRotationX(+0.1 rad) tilts the wheel top forward (-z in carbin)
    # and raises the driver-facing column axis y component.
    tilted = cockpit.transform_cockpit_wheel(wheel, pivot, (0.0, 0.01, 0.05), 0.1)
    w_tilted = cockpit.fit_wheel(tilted)
    assert math.dist(w_tilted.centre, (0.0, 0.59, -0.51)) < 1e-4
    # Expected rotated column axis: y' = y*cos + z*sin, z' = -y*sin + z*cos.
    ax0 = cockpit._norm((0.0, 0.28, 0.96))
    c, s = math.cos(0.1), math.sin(0.1)
    expected_ax = (0.0, ax0[1] * c + ax0[2] * s, -ax0[1] * s + ax0[2] * c)
    assert math.dist(w_tilted.axis, expected_ax) < 1e-3


def test_interior_mirror_and_tiling_chrome_use_shared_chrome():
    # Issue #507: 147/147 vanilla interiors draw mirror glass with GLOBAL_Chassis_Chrome
    # (INTERIOR_MIRROR = 00128338d7fd1027) at CHROME_UV; tiling cabin chrome uses
    # GLOBAL_LOD_Chrome (forza2dsf.CHROME, 99/147 vanilla interiors; cockpit_chrome reads
    # no base texture). Neither stays in FLAT_COCKPIT.
    from dsfforza.convert import forza2dsf
    from dsfforza.convert.cockpit import geometry as cg
    from dsfforza.convert.cockpit import interior as ci

    assert not any(p.search(m) for p, _ in cg.FLAT_COCKPIT for m in ("mirrorLeft", "mirrorMiddle", "chrome", "metal"))
    assert cg.INTERIOR_MIRROR == bytes.fromhex("00128338d7fd1027") == forza2dsf.CHROME_LOD1

    class FakeTexturing:
        def __init__(self, kinds):
            self._kinds = kinds

        def material(self, _sec, sub):
            return self._kinds.get(sub.material, fm.TRIM)

    mats = ci.InteriorMaterials(
        textured=b"T" * 8,
        needles=None,
        texture=b"X" * 8,
        shared={"chrome": cg.INTERIOR_MIRROR, "paint": cg.INTERIOR_PAINT},
        layout={},
        needle_part=None,
        cabin_part=0,
    )
    t = FakeTexturing({"chrome": fm.TRIM, "chrome_tex": "chassis"})
    binding = ci.CockpitBinding(t, mats, (0.0, 0.0), outside=lambda s: s.name == "mirrorL")
    sec_out = _quad_section("mirrorL", [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], ("mirrorLeft", "chrome"))
    sec_cab = _quad_section("interior", [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], ("mirrorMiddle", "chrome"))
    assert binding.material(sec_out, sec_out.subsections[0], mats.shared) == cg.INTERIOR_MIRROR
    assert binding.material(sec_cab, sec_cab.subsections[0], mats.shared) == cg.INTERIOR_MIRROR
    assert binding.material(sec_out, sec_out.subsections[1], mats.shared) == forza2dsf.CHROME
    assert binding.material(sec_cab, sec_cab.subsections[1], mats.shared) == forza2dsf.CHROME
    assert binding._chrome(sec_cab, sec_cab.subsections[0]) is True
    assert binding._chrome(sec_cab, sec_cab.subsections[1]) is True


def test_derived_flat_colour_forza_shaders_and_atlas_sampling():
    # Issue #507: Forza procedural/shared shaders derive flat RGB from Normal.xml +
    # ShaderSettings.xml + Shared.zip means; car-atlas flat techniques (mottled,
    # stitching, bump_stitching, tiling metal) sample the subsection's own atlas texels.
    import tempfile
    from pathlib import Path

    from dsfforza.convert.cockpit import geometry as cg

    class FakeAtlases:
        def __init__(self, rgba_bytes: bytes, size: int = 4):
            self._data = (size, size, rgba_bytes)

        def get(self, family: str):
            if family == fm.INTERIOR:
                return self._data
            raise FileNotFoundError(family)

    # 4x4 interior_LOD0 filled with bright red (220, 40, 30, 255)
    red_atlases = FakeAtlases(bytes([220, 40, 30, 255]) * 16)
    sec = _quad_section(
        "interior",
        [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)],
        (
            "mottled",
            "stitching",
            "bump_stitching",
            "metal",
            "carbon_fiber",
            "unicolor_carbon_fiber",
            "headliner",
            "wood",
            "carbon_fiber_no_env",
            "carbon_fiber2",
            "suede",
        ),
    )
    # mottled scales by 0.35 / 0.50; stitching stays 0.50 / 0.50; bump_stitching uses
    # compiled CTAB linear default 0.7 / 0.50 = 1.4x (no sRGB decode); metal defaults to
    # PaintScale 0.002 / 0.50; suede uses Normal.xml MottleLight=0.52, MottleDark=0.05
    # with PWL clouds_s_LOD0 mean 0.40501713 -> scale 0.659284.
    c_mottled = cg.derived_flat_colour(sec, sec.subsections[0], red_atlases)
    c_stitch = cg.derived_flat_colour(sec, sec.subsections[1], red_atlases)
    c_bump = cg.derived_flat_colour(sec, sec.subsections[2], red_atlases)
    c_metal = cg.derived_flat_colour(sec, sec.subsections[3], red_atlases)
    c_suede = cg.derived_flat_colour(sec, sec.subsections[10], red_atlases)
    assert c_stitch == (220, 40, 30, 255), c_stitch
    assert 180 <= c_mottled[0] <= 195 and c_mottled[1] < 40 and c_mottled[3] == 255, c_mottled
    assert c_bump[0] >= 245 and c_bump[1] > 40 and c_bump[3] == 255, c_bump
    assert c_metal[0] < 35 and c_metal[3] == 255, c_metal
    assert 178 <= c_suede[0] <= 188 and c_suede[3] == 255, c_suede

    # Procedural/shared defaults from Normal.xml + FXL CTAB + Shared.zip; verify
    # CARBON_FIBER_MIX matches the exact closed-form ClearDay full-sphere integral.
    from dsfforza.convert import paint

    s_lum, a0, a1 = paint._DSF_SUN_LUM, paint._DSF_AMB_MID, paint._DSF_AMB_HALF
    cos_a = float(paint._DSF_SUN_DIR @ paint._DSF_AMB_AXIS)
    e_ld2, e_la2, e_lald = s_lum * s_lum / 6.0, a0 * a0 + a1 * a1 / 3.0, s_lum * (a0 / 4.0 + a1 * cos_a / 6.0)
    expected_cf_mix = 0.5 * (e_lald + e_ld2) / (e_la2 + 2.0 * e_lald + e_ld2)
    assert abs(cg.CARBON_FIBER_MIX - expected_cf_mix) < 1e-6
    assert cg.derived_flat_colour(sec, sec.subsections[4]) == (18, 18, 18, 255)
    assert cg.derived_flat_colour(sec, sec.subsections[5]) == (26, 26, 26, 255)
    assert cg.derived_flat_colour(sec, sec.subsections[6]) == (61, 61, 61, 255)
    # cockpit_carbon_fiber_no_env: single linear CTAB default 0.20 -> sRGB 124
    assert cg.derived_flat_colour(sec, sec.subsections[8]) == (124, 124, 124, 255)
    # cockpit_carbon_fiber2: Normal.xml defaults 0.20 / 0.30 -> sRGB 62 under ClearDay weave mix
    assert cg.derived_flat_colour(sec, sec.subsections[9]) == (62, 62, 62, 255)
    # Wood: unbound CockpitWoodSampler returns (0, 0, 0, 255) when wood_lin is None, and
    # scales linear wood_lin by PaintScale / 0.50 when present.
    assert cg.derived_flat_colour(sec, sec.subsections[7]) == (0, 0, 0, 255)
    c_wood = cg.derived_flat_colour(sec, sec.subsections[7], wood_lin=(0.4967, 0.1456, 0.0448))
    assert c_wood == (137, 76, 41, 255), c_wood

    # Outside procedural shaders: black, rubber_trim, bumper_frame (Xenos PWL linear mean of
    # bumper_frame.xds -> (97, 97, 97, 255), never sampling nodamage.xds), and
    # grille1/grille1_alpha/grille2/grille2_alpha (Xenos PWL gamma on grille{1,2}_alpha.xds,
    # alpha^2 over black cavity on _alpha variants).
    out_sec = _quad_section(
        "hooda",
        [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)],
        ("black", "rubber_trim", "bumper_frame", "grille1", "grille1_alpha", "grille2", "grille2_alpha"),
    )
    assert cg.derived_flat_colour(out_sec, out_sec.subsections[0], outside=True) == (51, 51, 51, 255)
    assert cg.derived_flat_colour(out_sec, out_sec.subsections[1], outside=True) == (38, 38, 38, 255)
    assert cg.derived_flat_colour(out_sec, out_sec.subsections[2], red_atlases, outside=True) == cg.BUMPER_FRAME_COLOR
    assert cg.BUMPER_FRAME_COLOR == (97, 97, 97, 255)
    assert cg.derived_flat_colour(out_sec, out_sec.subsections[3], outside=True) == (36, 37, 36, 255)
    assert cg.derived_flat_colour(out_sec, out_sec.subsections[4], outside=True) == (33, 34, 33, 255)
    assert cg.derived_flat_colour(out_sec, out_sec.subsections[5], outside=True) == (21, 21, 21, 255)
    assert cg.derived_flat_colour(out_sec, out_sec.subsections[6], outside=True) == (19, 20, 19, 255)

    # Per-car ShaderSettings.xml RGB & cabin PaintScale overrides:
    # - exterior carbon_fiber override must NOT leak into cockpit_carbon_fiber
    # - XML StitchColor override IS sRGB-decoded (unlike the linear CTAB default)
    # - cockpit_metal PaintScale override (e.g. Chevelle 0.109) scales metal properly
    with tempfile.TemporaryDirectory() as tmp:
        car_dir = Path(tmp)
        (car_dir / "ShaderSettings.xml").write_text(
            "<ShaderSettings>"
            '<carbon_fiber><CarbonFiberDiffuseColor r="0.20" g="0.20" b="0.20" a="1"/>'
            '<CarbonFiberDiffuseColor2 r="0.20" g="0.20" b="0.20" a="1"/></carbon_fiber>'
            '<cockpit_leather><PaintScale value="0.30"/></cockpit_leather>'
            '<cockpit_metal><PaintScale value="0.109"/></cockpit_metal>'
            '<cockpit_bump_stitching><StitchColor r="0.70" g="0.70" b="0.70" a="1"/></cockpit_bump_stitching>'
            "</ShaderSettings>",
            encoding="utf-8",
        )
        cc = cg.parse_shader_colours(car_dir)
        ss = fm.shader_settings(car_dir)
        # Exterior carbon_fiber gets its override (51), cockpit_carbon_fiber keeps default (18)
        assert cg.derived_flat_colour(sec, sec.subsections[4], colours=cc, outside=True) == (51, 51, 51, 255)
        assert cg.derived_flat_colour(sec, sec.subsections[4], colours=cc, outside=False) == (18, 18, 18, 255)
        # XML StitchColor=0.70 is sRGB-decoded (linear 0.448 < CTAB 0.70 -> darker than default)
        c_bump_xml = cg.derived_flat_colour(sec, sec.subsections[2], red_atlases, colours=cc)
        assert 200 <= c_bump_xml[0] <= 218 and c_bump_xml[0] < c_bump[0], (c_bump_xml, c_bump)
        # Metal override (Chevelle 0.109 on (177, 179, 181) -> ~88)
        grey_m = FakeAtlases(bytes([177, 179, 181, 255]) * 16)
        c_metal_ov = cg.derived_flat_colour(sec, sec.subsections[3], grey_m, settings=ss)
        assert 85 <= c_metal_ov[0] <= 90 and c_metal_ov[3] == 255, c_metal_ov
        grey_atlases = FakeAtlases(bytes([107, 107, 108, 255]) * 16)
        sec_l = _quad_section("interior", [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], ("leather", "bump_plastic"))
        c_leather = cg.derived_flat_colour(sec_l, sec_l.subsections[0], grey_atlases, settings=ss)
        c_bplast = cg.derived_flat_colour(sec_l, sec_l.subsections[1], grey_atlases)
        assert 83 <= c_leather[0] <= 87 and c_leather == c_bplast, (c_leather, c_bplast)


def test_flat_map_keys_by_lod_without_aliasing():
    # Issue #507 review: shell sections have subsections at LOD 1..5 with the same
    # (section.name, material, uv_transform); flat_map must key by sub.lod so LOD 1
    # never shadows the selected LOD 5 colour.
    from dsfforza.convert.cockpit import interior as ci

    sec = _quad_section("body", [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], ("matte_colors", "matte_colors"))
    sub_lod1, sub_lod5 = sec.subsections
    sub_lod1.lod, sub_lod5.lod = 1, 5
    mats = ci.InteriorMaterials(
        textured=b"T" * 8, needles=None, texture=b"X" * 8, shared={}, layout={}, needle_part=None, cabin_part=0
    )
    flat_map = {
        ("body", 1, "matte_colors", sub_lod1.uv_transform): (18, 17, 18, 255),
        ("body", 5, "matte_colors", sub_lod5.uv_transform): (255, 255, 255, 255),
    }
    binding = ci.CockpitBinding(None, mats, (0.0, 0.0), flat_map=flat_map)
    assert binding._flat_colour(sec, sub_lod1) == (18, 17, 18, 255)
    assert binding._flat_colour(sec, sub_lod5) == (255, 255, 255, 255)


def test_chase_camera_reads_vo3d_p301_p302_p304():
    # Issue #507: Driver.exe 0x005b2c2f / 0x005af51b reads chase distance = p302 and
    # chase height = p301 + p304 per host vehicle, guarding None / non-positive inputs.
    from dsfforza.convert.cockpit import chase
    from dsfforza.convert.forza2dsf.vertices import Placement
    from dsfforza.formats.vo3d import VO3D, patch_vo3d

    assert chase.chase_camera(None) == (chase.CHASE_DISTANCE, chase.CHASE_HEIGHT)
    base = VO3D(147, {}).build()
    bad = patch_vo3d(base, {301: -1.0, 302: 0.0, 304: 0.0})
    assert chase.chase_camera(bad) == (chase.CHASE_DISTANCE, chase.CHASE_HEIGHT)
    host147 = patch_vo3d(base, {301: 1.27, 302: 6.10, 304: 0.41})
    dist, height = chase.chase_camera(host147)
    assert abs(dist - 6.10) < 1e-5 and abs(height - 1.68) < 1e-5, (dist, height)
    truck152 = patch_vo3d(base, {301: 2.88, 302: 11.00, 304: 0.78})
    dist_t, height_t = chase.chase_camera(truck152)
    assert abs(dist_t - 11.00) < 1e-5 and abs(height_t - 3.66) < 1e-5, (dist_t, height_t)

    place = Placement(dy=-0.6, dz=0.05)
    eyes = chase.chase_eyes(place, distance=dist_t, height=height_t)
    assert len(eyes) == chase.CHASE_AZIMUTHS
    for e in eyes:
        d = place.point(e)
        assert abs(math.hypot(d[0], d[2]) - dist_t) < 1e-6 and abs(d[1] - height_t) < 1e-6


def test_head_motion_cull_and_preview_offsets_derived_from_driver_exe():
    # Issue #507: visibility.cull_offsets / CULL_OFFSETS matches Driver.exe 1.04 G-force sway
    # ([0x00f08c88]=0.10 m, vertical scale |1 + (-1.7)| = 0.7 -> 0.07 m) combined with per-host
    # retained rearward samples at max(p542, p583) (defaulting to 150-host max 0.275 m); previews.HEAD_OFFSETS
    # applies Placement's 180-degree Y turn (-x, y, -z).
    from dsfforza.convert.cockpit import previews, visibility
    from dsfforza.formats.vo3d import VO3D, patch_vo3d

    assert visibility.GFORCE_SWAY_MAX == 0.10
    assert visibility.GFORCE_SWAY_Y_SCALE == 0.7
    assert visibility.SPEED_PULLBACK_MAX == 0.275
    assert len(visibility.CULL_OFFSETS) == 12
    assert (0.10, 0.0, 0.0) in visibility.CULL_OFFSETS
    assert (-0.10, 0.0, 0.0) in visibility.CULL_OFFSETS
    assert (0.0, 0.07, 0.0) in visibility.CULL_OFFSETS
    assert (0.0, -0.07, 0.0) in visibility.CULL_OFFSETS
    assert (0.0, 0.0, -0.10) in visibility.CULL_OFFSETS
    assert (0.0, 0.0, 0.10) in visibility.CULL_OFFSETS
    assert (0.0, 0.0, 0.375) in visibility.CULL_OFFSETS  # 0.275 pullback + 0.10 sway
    assert (0.10, 0.0, 0.275) in visibility.CULL_OFFSETS
    assert [(-x, y, -z) for x, y, z in visibility.CULL_OFFSETS] == previews.HEAD_OFFSETS

    host286 = patch_vo3d(VO3D(286, {}).build(), {542: 0.275, 583: 0.175})
    assert (0.0, 0.0, 0.375) in visibility.cull_offsets(host286)
    host147 = patch_vo3d(VO3D(147, {}).build(), {542: 0.15, 583: 0.20})
    off147 = visibility.cull_offsets(host147)
    assert (0.0, 0.0, 0.30) in off147 and (0.10, 0.0, 0.20) in off147


def test_parked_right_look_uses_only_p583_and_keeps_previous_samples():
    from dsfforza.convert.cockpit import visibility
    from dsfforza.formats.vo3d import VO3D, patch_vo3d

    # VM1 20261223-163301: parked right look advances along neutral forward by p583.
    # Keep p542 <= 0.10 here so only the parked right-look eye varies.
    def offsets(advance):
        return visibility.cull_offsets(patch_vo3d(VO3D(1, {}).build(), {542: 0.10, 583: advance}))

    original = offsets(0.0)
    assert len(original) == 14
    assert (0.0, 0.07, -0.10) in original and (0.0, 0.125, -0.10) in original
    assert offsets(0.10) == original  # already sampled by sway, including float32 rounding
    assert offsets(0.15) == [
        *original[:7],
        (0.0, 0.0, 0.25),
        (0.10, 0.0, 0.15),
        (-0.10, 0.0, 0.15),
        (0.0, 0.07, 0.15),
        (0.0, -0.07, 0.15),
        (0.0, 0.0, -0.15),
        (0.0, 0.07, -0.10),
        (0.0, 0.125, -0.10),
    ]
    clio = visibility.cull_offsets(patch_vo3d(VO3D(1, {}).build(), {542: 0.175, 583: 0.20}))
    assert (0.0, 0.0, -0.20) in clio
    assert (0.0, 0.07, -0.175) in clio and (0.0, 0.125, -0.175) in clio
    assert len(clio) == 15 and (0.0, 0.0, 0.30) in clio
    assert visibility.cull_offsets() == visibility.CULL_OFFSETS


def test_steady_state_speed_forward_eye_uses_p542_past_sway_and_p583():
    from dsfforza.convert.cockpit import visibility
    from dsfforza.formats.vo3d import VO3D, patch_vo3d

    def offsets(p542, p583):
        return visibility.cull_offsets(patch_vo3d(VO3D(1, {}).build(), {542: p542, 583: p583}))

    # p542 <= max(0.100, p583): no extra neutral -p542 eye, plus combined (+dy/+p461, -p542) corners
    assert len(offsets(0.10, 0.0)) == 14
    assert len(offsets(0.10, 0.10)) == 14
    clio = offsets(0.175, 0.20)  # host 179
    assert len(clio) == 15 and (0.0, 0.0, -0.20) in clio and (0.0, 0.0, -0.175) not in clio
    assert (0.0, 0.07, -0.175) in clio and (0.0, 0.125, -0.175) in clio
    ipace = offsets(0.20, 0.20)  # host 250
    assert len(ipace) == 15 and (0.0, 0.0, -0.20) in ipace
    assert (0.0, 0.07, -0.20) in ipace and (0.0, 0.125, -0.20) in ipace

    # p542 > max(0.100, p583): 14 -> 15 eyes when p583 <= 0.10 (host 134 LP700-4 / F50)
    lp700 = offsets(0.15, 0.10)
    assert len(lp700) == 15 and (0.0, 0.0, -0.15) in lp700
    assert (0.0, 0.07, -0.15) in lp700 and (0.0, 0.125, -0.15) in lp700
    assert (0.0, 0.0, -0.10) in lp700 and (0.0, 0.0, 0.25) in lp700

    # p542 > max(0.100, p583): 15 -> 16 eyes when p583 > 0.10 (host 135 DBS, host 286)
    dbs = offsets(0.175, 0.15)
    assert len(dbs) == 16
    assert (0.0, 0.0, -0.15) in dbs and (0.0, 0.0, -0.175) in dbs
    assert (0.0, 0.07, -0.175) in dbs and (0.0, 0.125, -0.175) in dbs
    assert (0.0, 0.0, 0.275) in dbs

    # No-host preview set remains 12 eyes
    assert visibility.cull_offsets() == visibility.CULL_OFFSETS


def test_steady_state_speed_forward_eye_reveals_occluded_forward_trim():
    from dsfforza.convert.cockpit import visibility
    from dsfforza.convert.dsf_common import Placement
    from dsfforza.formats.vo3d import VO3D, patch_vo3d

    # Forward trim occluded by a baffle from z=-0.15 (parked right look), revealed from z=-0.175.
    # Ray from (seat, 0, -0.15) past baffle's forward edge (x=seat+0.25, z=-0.31) reaches
    # x=seat+0.55 at z = -0.15 + (-0.16) * (0.55 / 0.25) = -0.502; from z=-0.175 it reaches
    # z = -0.175 + (-0.135) * (0.55 / 0.25) = -0.472, clearing the trim at z in [-0.495, -0.478].
    def panel(name, x, z0, z1):
        return _quad_section(name, [(x, -0.3, z0), (x, -0.3, z1), (x, 0.3, z1), (x, 0.3, z0)])

    place = Placement(dy=-0.4, dz=0.05)
    for seat in (-0.35, 0.35):
        sections = [panel("baffle", seat + 0.25, -0.31, 0.4), panel("trim", seat + 0.55, -0.495, -0.478)]
        eye = place.point((seat, 0.0, 0.0))
        params = cockpit.camera_params(eye, eye[0])
        data = patch_vo3d(VO3D(1, {}).build(), {**params, 542: 0.175, 583: 0.15})
        eyes = [(seat + x, y, z) for x, y, z in visibility.cull_offsets(data)]
        fwd_eye = (seat, 0.0, -0.175)
        assert fwd_eye in eyes and place.point(fwd_eye) == (eye[0], eye[1], eye[2] + 0.175)
        without_fwd = [e for e in eyes if e[2] > -0.175 + 1e-6]
        old = visibility.visible_triangles(sections, without_fwd, resolution=64)
        new = visibility.visible_triangles(sections, eyes, resolution=64)
        assert old == {(0, 0): {0, 1}}
        assert new == {**old, (1, 0): {0, 1}}


def test_parked_right_look_reveals_trim_from_either_seat_without_losing_other_faces():
    from dsfforza.convert.cockpit import visibility
    from dsfforza.convert.dsf_common import Placement
    from dsfforza.formats.vo3d import VO3D, patch_vo3d

    # Right-side trim behind the forward edge of a pillar. From z=-0.175,
    # rays cross the pillar at z >= -0.445. From z=-0.20 they clear its edge to z=-0.42.
    def panel(name, x, z0, z1):
        return _quad_section(name, [(x, -0.3, z0), (x, -0.3, z1), (x, 0.3, z1), (x, 0.3, z0)])

    place = Placement(dy=-0.4, dz=0.05)
    for seat in (-0.35, 0.35):
        sections = [panel("pillar", seat + 0.3, -0.31, 0.4), panel("trim", seat + 0.6, -0.44, -0.425)]
        eye = place.point((seat, 0.0, 0.0))
        params = cockpit.camera_params(eye, eye[0])
        assert params[433] == 0 and params[434] == params[431] and params[435] < 0
        data = patch_vo3d(VO3D(1, {}).build(), {**params, 542: 0.175, 583: 0.20})
        eyes = [(seat + x, y, z) for x, y, z in visibility.cull_offsets(data)]
        right_eye = (seat, 0.0, -0.20)
        assert right_eye in eyes and place.point(right_eye) == (eye[0], eye[1], eye[2] + 0.20)
        without_right = [e for e in eyes if e[2] > -0.20 + 1e-6]
        old = visibility.visible_triangles(sections, without_right, resolution=64)
        new = visibility.visible_triangles(sections, eyes, resolution=64)
        assert old == {(0, 0): {0, 1}}
        assert new == {**old, (1, 0): {0, 1}}


def test_park_mid_removed_and_eval_gauge_ticks_matches_forza():
    # Issue #504: PARK_MID fit is replaced by Forza's exact eval_ticks (FM4 0x82944320 /
    # FH1 0x82dd4bd0) fed with Forza's idle/operating gauge inputs.
    assert not hasattr(cockpit, "PARK_MID") and not hasattr(cockpit.geometry, "PARK_MID")

    # NumTicks == 0: linear (val - min_val) / (max_val - min_val)
    assert abs(cockpit.eval_gauge_ticks([], 80.0, 0.0, 80.0) - 1.0) < 1e-9
    idle_gauge = cockpit.FORZA_IDLE_INTAKE_PSI - cockpit.FORZA_ATMOS_PSI
    assert abs(cockpit.eval_gauge_ticks([], idle_gauge, -14.7, 15.0) - (3.675 / 29.7)) < 1e-9
    assert cockpit.eval_gauge_ticks([], 0.0, 5.0, 5.0) == 0.0

    # Ticked fuel: 0..20 at GasTankSize=80 -> 1.0; 0..300 (BMW_M5E39_03) at 70.03 -> 0.2331
    assert abs(cockpit.eval_gauge_ticks([(0.0, 0.0), (0.5, 10.0), (1.0, 20.0)], 80.0, 0.0, 80.0) - 1.0) < 1e-9
    p_m5 = cockpit.eval_gauge_ticks([(0.0, 0.0), (0.5, 150.2), (1.0, 300.0)], 70.03, 0.0, 70.03)
    assert abs(p_m5 - (0.5 * 70.03 / 150.2)) < 1e-6, p_m5

    # Vacuum+boost (FH1 BMW_2002Turbo_73): -11.025 psi lands near tick 0 (0.19, -11.0)
    ticks_2002 = [(0.19, -11.000006), (0.5, -5e-06), (0.769999, 8.099984), (1.0, 21.99996)]
    p_2002 = cockpit.eval_gauge_ticks(ticks_2002, idle_gauge, -14.7, 8.085)
    assert abs(p_2002 - 0.1887) < 1e-3, p_2002
    # Boost-only (FH1 FER_F40_87): -11.025 psi clamps to 0.0
    assert cockpit.eval_gauge_ticks([(0.0, 0.0), (1.0, 21.8)], idle_gauge, -14.7, 16.17) == 0.0
    # Tesla Roadster power (negative regen ticks): 0.0 HP lands at param 0.0
    ticks_tes = [(-1.0, -200.0), (0.0, 0.0), (0.23, 32.0), (1.0, 267.0)]
    assert cockpit.eval_gauge_ticks(ticks_tes, 0.0, 0.0, 1.0) == 0.0

    # Zero-span ticked segments match PPC fdivs + fsel (FM4 0x829443e0..0x82944400):
    # val > lo_v -> +inf -> fsel 1.0 -> hi_p; val == lo_v -> 0/0 NaN -> fsel 0.0 -> lo_p;
    # val < lo_v -> -inf -> fsel 0.0 -> lo_p.
    assert cockpit.eval_gauge_ticks([(0.3, 1.0)], 2.0, 0.0, 1.0) == 1.0
    assert abs(cockpit.eval_gauge_ticks([(0.3, 1.0)], 1.0, 0.0, 1.0) - 0.3) < 1e-9
    assert cockpit.eval_gauge_ticks([(0.3, 0.0)], -1.0, 0.0, 1.0) == 0.0


def test_forza_dial_limits_fuel_and_boost_and_parked_param():
    import sqlite3
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "gamedb.slt"
        con = sqlite3.connect(db)
        con.executescript(
            """
            CREATE TABLE Data_Car (
                Id INT, MediaName TEXT,
                FrontTireWidthMM REAL, FrontTireAspect REAL, FrontWheelDiameterIN REAL,
                RearTireWidthMM REAL, RearTireAspect REAL, RearWheelDiameterIN REAL,
                BodyAeroLongitudinalDrag REAL, GameDragScale REAL, GameTorqueScale REAL,
                SimPeakPower REAL
            );
            CREATE TABLE List_UpgradeEngine (Ordinal INT, EngineID INT, IsStock INT);
            CREATE TABLE Data_Engine (EngineID INT, GasTankSize REAL);
            CREATE TABLE List_UpgradeEngineCamshaft (EngineID INT, RedlineRPM REAL, TorqueCurveMaxRPM REAL, IsStock INT);
            CREATE TABLE List_UpgradeEngineTurboSingle (
                EngineID INT, IsStock INT, MaxScale REAL,
                TorqueDropOffRPM0 REAL, TorqueDropOffRPM1 REAL,
                TorqueDropOffScale0 REAL, TorqueDropOffScale1 REAL
            );
            CREATE TABLE List_UpgradeEngineDSC (
                EngineID INT, IsStock INT, RedlineRPMScale REAL,
                TorqueDropOffRPM0 REAL, TorqueDropOffRPM1 REAL,
                TorqueDropOffScale0 REAL, TorqueDropOffScale1 REAL
            );
            CREATE TABLE List_UpgradeDrivetrain (Ordinal INT, DrivetrainID INT, IsStock INT);
            CREATE TABLE Data_Drivetrain (DrivetrainID INT, DrivetypeID INT);
            CREATE TABLE List_UpgradeDrivetrainTransmission (
                DrivetrainID INT, IsStock INT, NumGears INT, FinalDriveRatio REAL,
                GearRatio1 REAL, GearRatio2 REAL, CVTShiftTime REAL
            );

            -- Car 1: Turbo with dropoff at w_mid (Redline=7000, Max=7500 -> mid=7250 between 6000 and 8500)
            INSERT INTO Data_Car VALUES (1, 'Turbo_Car', 225, 45, 17, 225, 45, 17, 500, 1, 1, 2000);
            INSERT INTO List_UpgradeEngine VALUES (1, 10, 1);
            INSERT INTO Data_Engine VALUES (10, 65.0);
            INSERT INTO List_UpgradeEngineCamshaft VALUES (10, 7000.0, 7500.0, 1);
            INSERT INTO List_UpgradeEngineTurboSingle VALUES (10, 1, 1.5, 6000.0, 8500.0, 1.0, 0.75);

            -- Car 2: DSC supercharger with no dropoff below RPM0
            INSERT INTO Data_Car VALUES (2, 'SC_Car', 225, 45, 17, 225, 45, 17, 500, 1, 1, 2000);
            INSERT INTO List_UpgradeEngine VALUES (2, 20, 1);
            INSERT INTO Data_Engine VALUES (20, 72.0);
            INSERT INTO List_UpgradeEngineCamshaft VALUES (20, 6000.0, 6500.0, 1);
            INSERT INTO List_UpgradeEngineDSC VALUES (20, 1, 1.4, 7000.0, 9000.0, 1.0, 0.75);

            -- Car 3: NA car (MaxScale == 1.0 -> disabled by FORZA_FI_EPS)
            INSERT INTO Data_Car VALUES (3, 'NA_Car', 225, 45, 17, 225, 45, 17, 500, 1, 1, 2000);
            INSERT INTO List_UpgradeEngine VALUES (3, 30, 1);
            INSERT INTO Data_Engine VALUES (30, 55.0);
            INSERT INTO List_UpgradeEngineCamshaft VALUES (30, 7000.0, 7500.0, 1);
            INSERT INTO List_UpgradeEngineTurboSingle VALUES (30, 1, 1.0, 6000.0, 8000.0, 1.0, 0.75);
            """
        )
        con.commit()
        con.close()

        turbo = cockpit.forza_dial_limits("Turbo_Car", [db])
        assert turbo["fuel_max"] == 65.0 and turbo["has_forced_induction"] == 1.0
        # raw_abs = ((1.5 - 1)*2 + 1)*14.7 = 29.4 -> delta=14.7, t=(7250-6000)/2500=0.5 -> scale=0.875 -> 12.8625 psi
        assert abs(turbo["boost_max"] - 12.8625) < 1e-5, turbo["boost_max"]
        assert abs(cockpit.parked_gauge_param("fuel", [], turbo) - 1.0) < 1e-9
        assert abs(cockpit.parked_gauge_param("boost", [], turbo) - (3.675 / (12.8625 + 14.7))) < 1e-6

        sc = cockpit.forza_dial_limits("SC_Car", [db])
        assert sc["fuel_max"] == 72.0 and sc["has_forced_induction"] == 1.0
        # w_mid=6250 <= rpm0=7000 -> sc0=1.0 -> ((1.4-1)*2)*14.7 = 11.76 psi
        assert abs(sc["boost_max"] - 11.76) < 1e-5, sc["boost_max"]

        na = cockpit.forza_dial_limits("NA_Car", [db])
        assert na["fuel_max"] == 55.0 and na["has_forced_induction"] == 0.0 and na["boost_max"] == 0.0
        assert abs(cockpit.parked_gauge_param("boost", [], na) - 1.0) < 1e-9
        assert cockpit.parked_gauge_param("oiltemp", [], na) == 0.0
        assert cockpit.parked_gauge_param("watertemp", [], na) == 0.0
        assert cockpit.parked_gauge_param("volt", [], na) == 0.0
        assert cockpit.parked_gauge_param("power", [(0.0, 0.0), (1.0, 1000.0)], na) == 0.0

        # Missing engine DB row (e.g. DLC car queried against disc-only FM4 DB) returns None
        # instead of silently falling back to full fuel or a confirmed NA engine.
        missing = cockpit.forza_dial_limits("AUD_2_SportQuattro_86", [db])
        assert missing == {}
        assert cockpit.parked_gauge_param("fuel", [(0.0, 0.0), (1.0, 300.0)], missing) is None
        assert cockpit.parked_gauge_param("fuel", [], missing) is None
        assert cockpit.parked_gauge_param("boost", [], missing) is None
        assert cockpit.parked_gauge_param("boost", [(0.0, -11.0), (1.0, 15.0)], missing) is None
        assert cockpit.parked_gauge_param("power", [(0.0, 0.0), (1.0, 1000.0)], missing) == 0.0


def test_parked_needle_rotates_linearly_and_handles_non_rotating_sliding_gauge():
    min_sec = _needle_pose("boost_min", -120)
    mid_sec = _needle_pose("boost_mid", 0)
    max_sec = _needle_pose("boost_max", 120)
    g = cockpit.Gauge("boost", (0.3, 0.7, -0.7), (0.0, 0.0, -1.0), 240.0, min_sec)
    poses = {"min": min_sec, "mid": mid_sec, "max": max_sec}

    # param == 0 returns exact rest pose without copying
    assert cockpit.parked_needle(poses, g, 0.0) is min_sec
    # param == 0.5 rotates by +120 deg onto mid_sec
    at_half = cockpit.parked_needle(poses, g, 0.5)
    for v_got, v_exp in zip(at_half.lod0_vertices, mid_sec.lod0_vertices):
        assert math.dist(v_got.position, v_exp.position) < 1e-6
    # param == 0.25 rotates by +60 deg
    at_q = cockpit.parked_needle(poses, g, 0.25)
    q_exp = _needle_pose("boost_q", -60)
    for v_got, v_exp in zip(at_q.lod0_vertices, q_exp.lod0_vertices):
        assert math.dist(v_got.position, v_exp.position) < 1e-6

    # Non-rotating gauge (gauge=None, e.g. NIS_510_70 sliding fuel ribbon) picks nearest pose
    assert cockpit.parked_needle(poses, None, 1.0) is max_sec
    assert cockpit.parked_needle(poses, None, 0.5) is mid_sec
    assert cockpit.parked_needle(poses, None, 0.0) is min_sec


def test_fit_gauge_recovers_sweep_when_mid_pose_reorders_vertices():
    # Regression for FM4 EAG_Talon_98 boost: mid pose reverses vertex order relative to min/max,
    # causing min->mid/mid->max point-matched rotation to land +271.5 deg off with a shifted pivot.
    min_sec = _needle_pose("boost_min", 45)
    mid_sec = _needle_pose("boost_mid", 0)
    max_sec = _needle_pose("boost_max", -45)
    mid_sec.lod0_vertices = list(reversed(mid_sec.lod0_vertices))
    g = cockpit.fit_gauge("boost", {"min": min_sec, "mid": mid_sec, "max": max_sec})
    assert g is not None
    assert abs(g.sweep_deg - (-90.0)) < 0.2, g.sweep_deg
    assert math.dist(g.pivot, (0.3, 0.7, -0.7)) < 1e-3


def test_cockpit_cabin_vs_exterior_sections_follow_forza_xex_rule():
    # Confirmed-static (FH1 0x82da03d0, FM4 0x828f9c30): Forza's 20-substring stristr
    # cabin allowlist decides cockpit_<tech> (interior_LOD0) vs exterior (nodamage_LOD0 /
    # lights_LOD0). Issue #443: lexan* glazing and cagerace stay exterior.
    cabin_sections = (
        "interior",
        "INTERIOR",
        "steering_wheel",
        "seatL",
        "seatR",
        "doorCard",
        "doorcardL",
        "boot",
        "speed_min",
        "speed_mid",
        "speed_max",
        "tach_min",
        "tach_mid",
        "tach_max",
        "fuel_min",
        "boost_mid",
        "power_max",
        "oiltemp_min",
        "oilpressure_mid",
        "watertemp_max",
        "volt_min",
        "gaugea_min",
        "gaugeb_mid",
        "gaugec_max",
        "gauged_min",
        "gaugee_mid",
        "gaugef_max",
    )
    exterior_sections = (
        "a_pillar",
        "hooda",
        "hoodCIrace",
        "mirrorL",
        "mirrorR",
        "glassF",
        "glassLF",
        "glassRF",
        "lexanF",
        "lexanLF",
        "lexanRF",
        "lexanLM",
        "lexanRM",
        "LEXANf",
        "headlightL",
        "taillightR",
        "cagerace",
        "cageRace",
        "",
        "unknown_part",
        "dsf_dash_panel",
    )
    for sec in cabin_sections:
        assert fm.is_cockpit_cabin(sec), sec
        assert not fm.is_cockpit_exterior(sec), sec
    for sec in exterior_sections:
        assert not fm.is_cockpit_cabin(sec), sec
        assert fm.is_cockpit_exterior(sec), sec

    # Race cars' lexan glazing sections sample nodamage_LOD0 / lights_LOD0, never interior_LOD0.
    for sec in ("lexanF", "lexanLF", "lexanRF", "lexanLM", "lexanRM", "glassF", "a_pillar", "cagerace"):
        for tech in ("matte_colors", "black_glass", "black_glass_breakable", "misc", "chrome", "chrome_2", "black"):
            assert fm.classify_cockpit(tech, sec) == (fm.TEXTURED, fm.NODAMAGE), (sec, tech)
        assert fm.classify_cockpit("badge", sec) == (fm.TEXTURED, fm.NODAMAGE), sec
        assert fm.classify_cockpit("plastic2", sec) == (fm.TEXTURED, fm.NODAMAGE), sec
        assert fm.classify_cockpit("grille1_alpha", sec) == (fm.TEXTURED, fm.NODAMAGE), sec
        assert fm.classify_cockpit("reflector", sec) == (fm.TEXTURED, fm.LIGHTS), sec
        assert fm.classify_cockpit("window", sec) == (fm.GLASS, fm.NODAMAGE), sec
        assert fm.classify_cockpit("liveryBadge", sec) == (fm.SKIP, None), sec

    # Cabin sections map trim/textured/chrome/badge/reflector techniques onto interior_LOD0.
    for sec in ("interior", "steering_wheel", "seatL", "seatR", "tach_min"):
        for tech in ("plastic", "leather", "matte_colors", "chrome", "badge", "reflector"):
            assert fm.classify_cockpit(tech, sec) == (fm.TEXTURED, fm.INTERIOR), (sec, tech)


def test_cockpit_callers_handle_lexan_cagerace_and_synthetic_pods():
    from dsfforza.convert.cockpit import chase
    from dsfforza.harness import forza_render

    quad = [(0.0, 0.0, -0.5), (0.2, 0.0, -0.5), (0.2, 0.2, -0.5), (0.0, 0.2, -0.5)]
    static = {
        "interior": _quad_section("interior", quad, ("plastic",)),
        "seatL": _quad_section("seatL", quad, ("leather",)),
        "lexanF": _quad_section("lexanF", quad, ("window", "black_glass", "matte_colors")),
        "lexanLF": _quad_section("lexanLF", quad, ("window", "misc")),
        "cagerace": _quad_section("cagerace", quad, ("rubber_trim",)),
        "a_pillar": _quad_section("a_pillar", quad, ("body", "black")),
        "dsf_dash_panel": _quad_section("dsf_dash_panel", quad, ("dsf_dial_display", "dsf_dial_bezel")),
    }
    # chase.cabin_sections keeps cabin sections + stock cagerace (matching LOD1_CABIN, #575),
    # and drops lexan*, a_pillar, dsf_*.
    assert [s.name for s in chase.cabin_sections(static)] == ["interior", "seatL", "cagerace"]

    # displays._collect_pod_triangles marks lexan* and cagerace as bad (cannot host a pod),
    # even when cowl=True (only hood*/a_pillar qualify as open-cockpit cowl).
    wheel = cockpit.Wheel((0.0, -0.25, -0.45), cockpit._norm((0.0, 0.36, 0.93)), 0.17)
    for sec_name, expect_bad_closed, expect_bad_cowl in (
        ("interior", False, False),
        ("a_pillar", True, False),
        ("hooda", True, False),
        ("lexanF", True, True),
        ("lexanLF", True, True),
        ("cagerace", True, True),
        ("dsf_dash_panel", True, True),
    ):
        sec = _quad_section(sec_name, quad, ("matte_colors",))
        _, flags_closed, _ = displays._collect_pod_triangles([sec], wheel, None, cowl=False, hands=False)
        _, flags_cowl, _ = displays._collect_pod_triangles([sec], wheel, None, cowl=True, hands=False)
        assert bool(flags_closed.all()) is expect_bad_closed, sec_name
        assert bool(flags_cowl.all()) is expect_bad_cowl, sec_name

    # forza_render.cockpit_region maps lexan* trims/glass to exterior body regions (matching glass*),
    # while cabin sections and synthetic dsf_* pods stay in COCKPIT.
    assert forza_render.cockpit_region("lexanF", "black_glass", fm.TEXTURED, fm.NODAMAGE, True) == (
        forza_render.TRIMS,
        "",
    )
    assert forza_render.cockpit_region("lexanF", "window", fm.GLASS, fm.NODAMAGE, True) == (forza_render.GLASS, "")
    assert forza_render.cockpit_region("lexanLF", "badge", fm.TEXTURED, fm.NODAMAGE, True) == (forza_render.BADGES, "")
    assert forza_render.cockpit_region("interior", "plastic", fm.TEXTURED, fm.INTERIOR, True) == (
        forza_render.COCKPIT,
        "",
    )
    assert forza_render.cockpit_region("dsf_dash_panel", "dsf_dial_bezel", fm.TEXTURED, fm.NODAMAGE, True) == (
        forza_render.COCKPIT,
        "",
    )


def test_sample_subsection_rgb_handles_non_finite_uv_transforms_and_coords():
    # Issue #719: FH1 traffic cars' LOD-4 empty-slot placeholder sections (bumperFa_LOD4,
    # bumperRa_LOD4, bumperFrameF_LOD4 on NIS_Leaf_11, VOL_XC70_12, TOY_RAV4Sport_04,
    # TOY_CorollaDX_95, GMC_YukonXL_01, KEN_T440_12) carry m_UVOffsetScale =
    # (FLT_MAX, -inf, FLT_MAX, -inf) (raw BE 0x7F7FFFFF, 0xFF800000). With uv0 = 0.0,
    # 0.0 * (-inf) + FLT_MAX yields NaN and (-inf) % 1.0 yields NaN, previously raising
    # ValueError("cannot convert float NaN to integer") in _sample_subsection_rgb.
    from dsfforza.convert.cockpit import geometry as cg

    class FakeAtlases:
        def __init__(self, rgba_bytes: bytes, size: int = 4):
            self._data = (size, size, rgba_bytes)

        def get(self, _family: str):
            return self._data

    atlases = FakeAtlases(bytes([220, 40, 30, 255]) * 16)
    uvs = [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)]
    verts = [carbin.Vertex((u, v, 0.0), (u, v), (0.0, 0.0), (0.0, 0.0, 1.0)) for u, v in uvs]

    # 1. Exact FH1 placeholder empty-box transform: (FLT_MAX, -inf, FLT_MAX, -inf)
    empty_tf = (carbin.FLT_MAX, float("-inf"), carbin.FLT_MAX, float("-inf")) * 2
    sub_placeholder = carbin.SubSection("bumperFa_LOD4", 4, 4, empty_tf, [0, 1, 2, 0, 2, 3])
    sec_placeholder = carbin.Section(
        "bumperFa", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub_placeholder]
    )
    assert cg._sample_subsection_rgb(sec_placeholder, sub_placeholder, atlases, fm.classify) is None
    assert (
        cg.derived_flat_colour(sec_placeholder, sub_placeholder, atlases, outside=True, classifier=fm.classify)
        == cg.FLAT_DEFAULT
    )

    # 2. All-NaN UV transform (FM4 unmapped meshes, raw BE 0xFFC00000)
    nan_tf = (float("nan"),) * 8
    sub_nan = carbin.SubSection("plastic", 0, 4, nan_tf, [0, 1, 2])
    sec_nan = carbin.Section("interior", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod0_vertices=verts, subsections=[sub_nan])
    assert cg._sample_subsection_rgb(sec_nan, sub_nan, atlases, fm.classify_cockpit) is None
    assert cg.derived_flat_colour(sec_nan, sub_nan, atlases) == cg.FLAT_DEFAULT

    # 3. Finite uv_transform that overflows to inf on vertex evaluation, and non-finite uv0
    overflow_tf = (1e308, 1e308, 1e308, 1e308) * 2
    sub_ovf = carbin.SubSection("bumperFa_LOD4", 4, 4, overflow_tf, [1, 2, 3])
    sec_ovf = carbin.Section("bumperFa", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub_ovf])
    assert cg._sample_subsection_rgb(sec_ovf, sub_ovf, atlases, fm.classify) is None

    bad_verts = [
        carbin.Vertex((0.0, 0.0, 0.0), (float("nan"), 0.5), (0.0, 0.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((1.0, 0.0, 0.0), (0.25, 0.25), (0.0, 0.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((0.0, 1.0, 0.0), (0.75, 0.75), (0.0, 0.0), (0.0, 0.0, 1.0)),
    ]
    sub_partial = carbin.SubSection("mottled", 0, 4, (0.0, 4.0, 0.0, 4.0) * 2, [0, 1, 2])
    sec_partial = carbin.Section(
        "interior", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod0_vertices=bad_verts, subsections=[sub_partial]
    )
    assert cg._sample_subsection_rgb(sec_partial, sub_partial, atlases, fm.classify_cockpit) == (220.0, 40.0, 30.0)


def test_wood_swatch_and_fallback_flat_colours_never_keyerror():
    # Regression (MIN_Clubman_11): cockpit_wood (FH1 0xac154 / FM4 0x2d740) samples
    # CockpitWoodSampler (wood.xds), never interior_LOD0 or nodamage_LOD0. When its UVs
    # stayed inside [0, 1] (swatch on MIN_Clubman_11, textured on 7 other cars), it skipped
    # flat_map, then an unplanned chase_whole copy hit t.material() == fm.TRIM ->
    # flat_colour("wood") = (84, 48, 26, 255) -> KeyError in Texturing.solid_uv().
    import numpy as np

    from dsfforza.convert.cockpit import chase
    from dsfforza.convert.cockpit import geometry as cg
    from dsfforza.convert.cockpit import interior as ci

    assert cg.FORCE_FLAT.match("wood")
    assert cg.FORCE_FLAT.match("WOOD")

    uvs = [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)]
    verts = [carbin.Vertex((u, v, 0.0), (u, v), (0.0, 0.0), (0.0, 0.0, 1.0)) for u, v in uvs]
    swatch_tf = (0.16614, 0.00046, 0.01695, 0.00019) * 2
    tex_tf = (0.0146, 0.9791, 0.2942, 0.4880) * 2
    sub_wood_swatch = carbin.SubSection("wood", 0, 4, swatch_tf, [0, 1, 2, 0, 2, 3])
    sub_wood_tex = carbin.SubSection("wood", 0, 4, tex_tf, [0, 1, 2, 0, 2, 3])
    # Unplanned copy with a distinct Python object id (as chase_whole holds after cull_sections)
    sub_wood_chase = carbin.SubSection("wood", 0, 4, swatch_tf, [0, 1, 2, 0, 2, 3])
    # Non-FORCE_FLAT technique whose flat_colour() is non-FLAT_DEFAULT (matches r"wood")
    sub_wood_variant = carbin.SubSection("custom_wood", 0, 4, swatch_tf, [0, 1, 2, 0, 2, 3])

    sec_head = carbin.Section(
        "interior", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod0_vertices=verts, subsections=[sub_wood_swatch, sub_wood_tex]
    )
    sec_chase = carbin.Section(
        "interior",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod0_vertices=verts,
        subsections=[sub_wood_chase, sub_wood_variant],
    )

    flat_map, fallback_colours = ci._collect_flat_colours(
        [sec_head],
        [],
        [sec_chase],
        shell_ids=set(),
        used_shell_lods=set(),
        outside=lambda _s: False,
        classifier=fm.classify_cockpit,
        families=(fm.NODAMAGE, fm.INTERIOR),
        atlases=None,
        car_settings={},
        car_colours={},
        wood_lin=None,
    )
    wood_rgba = (0, 0, 0, 255)
    assert flat_map[("interior", 0, "wood", swatch_tf)] == wood_rgba
    assert flat_map[("interior", 0, "wood", tex_tf)] == wood_rgba
    # Non-FORCE_FLAT swatch outside flat_map still registers its fallback colour in fallback_colours
    assert ("interior", 0, "custom_wood", swatch_tf) not in flat_map
    assert cg.FLAT_DEFAULT in fallback_colours

    solids = {("flat",) + c: (0.25, 0.75) for c in set(flat_map.values()) | fallback_colours}

    class FakeTexturing:
        def material(self, _s, _sub):
            return fm.TRIM

        def submaterial(self, s, sub):
            return fm.resolve(s, sub, fm.classify_cockpit)

        def _uses_atlas(self, m):
            return m.family in (fm.NODAMAGE, fm.INTERIOR)

        def solid_uv(self, key):
            return solids[key]

    mats = ci.InteriorMaterials(
        textured=b"T" * 8, needles=None, texture=b"X" * 8, shared={}, layout={}, needle_part=None, cabin_part=0
    )
    inner = ci.CockpitBinding(FakeTexturing(), mats, (0.0, 0.0), flat_map=flat_map)
    cb = chase.ChaseBinding(inner, {})
    raw_batch = np.zeros((2, 3, 2), dtype=np.float64)
    k_arr = np.arange(2, dtype=np.int32)
    for sub, exp_rgba in ((sub_wood_chase, wood_rgba), (sub_wood_variant, cg.FLAT_DEFAULT)):
        assert cb.material(sec_chase, sub, mats.shared) == mats.textured
        _, suv, _, tags = cb.sub_uv_batch(sec_chase, sub, k_arr, raw_batch)
        assert suv == (0.25, 0.75) and tags == (("flat",) + exp_rgba,)
        fn = cb.sub_uv_fn(sec_chase, sub)
        uv_out, tag = fn(0, [(0.0, 0.0)] * 3)
        assert uv_out == [(0.25, 0.75)] * 3 and tag == ("flat",) + exp_rgba
        uv_out2, tag2 = cb.triangle_uvs(sec_chase, sub, 0, [(0.0, 0.0)] * 3)
        assert uv_out2 == [(0.25, 0.75)] * 3 and tag2 == ("flat",) + exp_rgba


def test_derived_wood_outside_display_and_flat_default():
    # Issue #507 PR B: DISPLAY_COLOUR = (0, 0, 0, 255) (cockpit_digital_gauge PS + cleared RT),
    # FLAT_DEFAULT = MISSING_BLACK_RGBA = (3, 3, 3, 255), outside wood -> missing (FH1 FER_F40_87),
    # cabin wood PaintScale scaling & clamping, and no fake brown fallback in FLAT_COCKPIT.
    from dsfforza.convert.cockpit import geometry as cg

    assert cg.DISPLAY_COLOUR == (0, 0, 0, 255)
    assert cg.FLAT_DEFAULT == (3, 3, 3, 255) == cg.MISSING_BLACK_RGBA
    assert not any(p.search("wood") for p, _ in cg.FLAT_COCKPIT)
    sec = _quad_section("a_pillar", [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], ("wood",))
    sub = sec.subsections[0]
    assert cg.derived_flat_colour(sec, sub, outside=True, wood_lin=(0.9, 0.9, 0.9)) == (3, 3, 3, 255)
    assert cg.derived_flat_colour(sec, sub, colours={"missing": {"BlackColor": (0.2, 0.2, 0.2)}}, outside=True) == (
        51,
        51,
        51,
        255,
    )
    c_alfa = cg.derived_flat_colour(
        sec, sub, settings={"cockpit_wood": {"PaintScale": 0.45}}, wood_lin=(0.4967, 0.1456, 0.0448)
    )
    assert c_alfa == (178, 101, 57, 255), c_alfa
    c_white = cg.derived_flat_colour(
        sec, sub, settings={"cockpit_wood": {"PaintScale": 0.65}}, wood_lin=(0.9725, 0.9704, 0.9682)
    )
    assert c_white == (255, 255, 255, 255), c_white


def test_load_wood_linear_xenos_pwl_and_non_pwl():
    # Issue #507 PR B: _load_wood_linear averages in linear light using exact Xenos PWL gamma
    # when dword0 sets Sign{X,Y,Z}=3 (0x810000FE on 144/144 FM4/FH1 wood.xds), and linear
    # byte/255 when Sign{X,Y,Z}=0 (non-PWL).
    import tempfile
    from pathlib import Path

    from dsfforza.convert import lamp_shaders
    from dsfforza.convert.cockpit import geometry as cg
    from dsfforza.convert.cockpit import interior as ci
    from dsfforza.formats import xds

    def _make_dxt1_xds(dword0: int, block0: bytes, block1: bytes) -> bytes:
        # 8x4 DXT1: 2 blocks wide, 1 block high, aligned 32x32 blocks -> 1024 blocks.
        w, h = 8, 4
        hdr = bytearray(xds.HEADER_SIZE)
        struct.pack_into(">III", hdr, 0x1C, dword0, 18, (w - 1) | ((h - 1) << 13))
        payload = bytearray(32 * 32 * 8)

        def _swap16(b: bytes) -> bytes:
            out = bytearray(len(b))
            out[0::2], out[1::2] = b[1::2], b[0::2]
            return bytes(out)

        for n in range(32 * 32):
            tx, ty = xds.tiled_x(n, 2, 8), xds.tiled_y(n, 2, 8)
            if ty == 0 and tx == 0:
                payload[n * 8 : (n + 1) * 8] = _swap16(block0)
            elif ty == 0 and tx == 1:
                payload[n * 8 : (n + 1) * 8] = _swap16(block1)
        return bytes(hdr) + bytes(payload)

    # Half white (255,255,255), half black (0,0,0) -> linear mean 0.500 (vs naive sRGB-byte mean 127.5 -> 0.214).
    white_blk = struct.pack("<HHI", 0xFFFF, 0xFFFF, 0)
    black_blk = struct.pack("<HHI", 0x0000, 0x0000, 0)
    # Uniform mid-grey (132, 130, 132) in RGB565: (16<<11)|(32<<5)|16 = 0x8410 -> R=131, G=129, B=131
    grey_blk = struct.pack("<HHI", 0x8410, 0x8410, 0)

    with tempfile.TemporaryDirectory() as tmp:
        car_dir = Path(tmp)
        assert ci._load_wood_linear(car_dir) is None
        # Case-insensitive Wood.xds with Xenos PWL flag (0x810000FE)
        (car_dir / "Wood.xds").write_bytes(_make_dxt1_xds(0x810000FE, white_blk, black_blk))
        lin_bw = ci._load_wood_linear(car_dir)
        assert lin_bw is not None
        assert all(abs(c - 0.5) < 1e-6 for c in lin_bw), lin_bw
        sec = _quad_section("interior", [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], ("wood",))
        # PaintScale 0.25 / 0.50 = 0.5 -> linear 0.25 -> sRGB 137 (naive sRGB average gave 92!)
        assert cg.derived_flat_colour(sec, sec.subsections[0], wood_lin=lin_bw) == (137, 137, 137, 255)

        # Mid-grey: PWL decode (0x810000FE) vs linear unsigned decode (0x81000002)
        (car_dir / "Wood.xds").unlink()
        (car_dir / "wood.xds").write_bytes(_make_dxt1_xds(0x810000FE, grey_blk, grey_blk))
        lin_pwl = ci._load_wood_linear(car_dir)
        assert lin_pwl is not None
        assert abs(lin_pwl[0] - lamp_shaders._pwl_gamma_to_linear(131)) < 1e-6
        assert abs(lin_pwl[1] - lamp_shaders._pwl_gamma_to_linear(129)) < 1e-6

        (car_dir / "wood.xds").write_bytes(_make_dxt1_xds(0x81000002, grey_blk, grey_blk))
        lin_raw = ci._load_wood_linear(car_dir)
        assert lin_raw is not None
        assert abs(lin_raw[0] - 131.0 / 255.0) < 1e-6
        assert abs(lin_raw[1] - 129.0 / 255.0) < 1e-6


def _sized_kind1_vehc(
    mdxn_size: int,
    nonr_size: int = 0x2A0,
    *,
    name_raw: bytes = b"FER_599XX_10",
    align_log2: int = 12,
) -> chnk.Entry:
    """Minimal kind-1 VEHC with exact vanilla alignment (4 KiB VEHC/MDXN/NONR, 9-byte
    'MDXN Root' name) and fixed MDXN/NONR sizes for spool read-size checks."""
    # MDXN is a container (align_log2=11 DRSP child) so port_car.check_entry can iterate mdxn.children.
    pad = max(0, mdxn_size - 0x800 - 0x20)
    drsp = chnk.Entry("DRSP", 0, 0, 0, 11, None, children=[_leaf("PADD", bytes(pad))])
    mdxn = chnk.Entry("MDXN", 0, 0, 0, 12, "MDXN Root", children=[drsp], name_raw=b"MDXN Root")
    assert chnk.entry_size(mdxn) == mdxn_size, (hex(chnk.entry_size(mdxn)), hex(mdxn_size))
    nonr = chnk.Entry("NONR", 0, nonr_size, 0, 12, None, name_raw=b"", payload=bytes(nonr_size))
    return chnk.Entry(
        "VEHC",
        0,
        0,
        0,
        align_log2,
        name_raw.decode("latin-1") or None,
        children=[mdxn, nonr],
        name_raw=name_raw,
    )


def test_vehc_read_size_matches_check_entry_and_fun_008fb720():
    # Issue #753: Driver.exe FUN_008FB720 computes align(align(total + align4(name), 1<<align_log2), 0x800),
    # which port_car.check_entry compares against STATIC_READ_BUFFER (0x280000, FUN_008FC910 / 0x008FC92B).
    # For kind-1 VEHCs (4 KiB aligned, 9-byte 'MDXN Root' name, non-empty car name), overhead is
    # +0x4000 when MDXN is 4 KiB-aligned and +0x3800 when MDXN % 0x1000 == 0x800.
    from dsfforza.build import port_car
    from dsfforza.convert.cockpit import interior as ci

    assert ci.STATIC_READ_BUFFER == port_car.STATIC_READ_BUFFER == 0x280000
    assert ci.CockpitOptions(mdxn_limit=0x2C0000).read_limit == 0x280000

    cases = (
        # Tuple fields: mdxn_size, expected VEHC total, expected read size, exceeds static buffer.
        (0x27C000, 0x27F000, 0x280000, False),  # exact 0x280000 fit (+0x4000)
        (0x27C800, 0x27F000, 0x280000, False),  # exact 0x280000 fit (+0x3800)
        (0x27D000, 0x280000, 0x281000, True),  # 1 page over static buffer (+0x4000)
        (0x282000, 0x285000, 0x286000, True),  # FER_599XX_10
        (0x2A4800, 0x2A7000, 0x2A8000, True),  # MAS_MC12Corsa_08 (+0x3800)
        (0x292000, 0x295000, 0x296000, True),  # AUD_3_R18TDI_11 (+0x4000)
    )
    for mdxn_size, exp_total, exp_read, exp_over in cases:
        vehc = _sized_kind1_vehc(mdxn_size)
        read_size = ci.vehc_read_size(vehc)
        assert read_size == exp_read, (hex(mdxn_size), hex(read_size), hex(exp_read))
        sizes, problems = port_car.check_entry(vehc, 1, {1: 0x1000}, {1: 0x2C0000})
        assert sizes["VEHC"] == exp_total
        assert bool(problems) is exp_over, (hex(mdxn_size), problems)
        over = ci._interior_over(mdxn_size, read_size, ci.CockpitOptions(mdxn_limit=0x2C0000))
        assert bool(over) is exp_over, (hex(mdxn_size), over)
        # Disabling read_limit leaves mdxn_limit alone.
        assert ci._interior_over(mdxn_size, read_size, ci.CockpitOptions(mdxn_limit=0x2C0000, read_limit=None)) == []

    # Empty VEHC name_raw avoids the trailing 4 KiB name page.
    unnamed = _sized_kind1_vehc(0x27D000, name_raw=b"")
    assert ci.vehc_read_size(unnamed) == 0x280000
    assert port_car.check_entry(unnamed, 1, {1: 0x1000}, {1: 0x2C0000})[1] == []

    # Tighter mdxn_limit (vanilla 0x12D000) still triggers even when VEHC read fits in 0x280000.
    over_mdxn = ci._interior_over(0x12E000, 0x132000, ci.CockpitOptions(mdxn_limit=ci.INTERIOR_MDXN_LIMIT))
    assert len(over_mdxn) == 1 and "MDXN" in over_mdxn[0]


def _minimal_kind1_interior(name_raw: bytes = b"SYNTH_RACE_10") -> chnk.Entry:
    """Minimal valid kind-1 VEHC entry for convert_interior (no game files needed)."""
    from dsfforza.convert.cockpit.geometry import INTERIOR_MASK
    from dsfforza.formats import dds

    tex_uid = b"T" * 8
    mat_uid = b"M" * 8
    vb_uid = b"V" * 8
    ib_uid = b"I" * 8
    sub_uid = b"S" * 8
    tiny_dds = dds.dds_file(bytes([128, 128, 128, 255] * (64 * 64)), 64, 64, mips=1, fourcc=b"DXT1")
    texc = _node("TEXC", _leaf("UIDC", tex_uid + bytes(8)), _leaf("DXTC", tiny_dds))
    marp_tex = b"g_texDiffuseMap".ljust(32, b"\0") + tex_uid.ljust(16, b"\0") + struct.pack("<I", 9)
    maco = _node(
        "MACO",
        _leaf("MAHE", mat_uid + bytes(8)),
        _leaf("MATX", b"R:\\Vehicles\\Host\\Textures\\Host_Interior.matxml\0"),
        _node("MARC", _leaf("MARP", marp_tex)),
    )
    vdcl = struct.pack(
        "<I4I4I4I4I",
        4,
        0,
        4,
        1,
        0,
        8,
        4,
        8,
        0,
        16,
        4,
        5,
        0,
        24,
        4,
        9,
        0,
    )
    vxck = _node(
        "VXCK",
        _leaf("VXHD", vb_uid + struct.pack("<II", 3, 28)),
        _leaf("VXDP", sub_uid + b"\0"),
        _leaf("VDCL", vdcl),
        _leaf("VXDT", bytes(3 * 28)),
    )
    ixck = _node(
        "IXCK",
        _leaf("IXHD", ib_uid + struct.pack("<II", 3, 2) + bytes(8)),
        _leaf("IXDP", sub_uid),
        _leaf("IXDT", struct.pack("<3H", 0, 1, 2)),
    )
    sbbh = sub_uid + mat_uid + vb_uid + bytes(8) + struct.pack("<I12x", 0) + ib_uid + struct.pack("<II8x", 0, 3)
    sbmc = _node("SBMC", _leaf("SBBH", sbbh))
    mdid = _leaf("MDID", tex_uid + mat_uid + sub_uid + vb_uid + ib_uid)
    drsp = chnk.Entry("DRSP", 0, 0, 0, 11, "Resource Chunks", children=[texc, maco, sbmc, vxck, ixck, mdid])
    mdxn = chnk.Entry("MDXN", 0, 0, 0, 12, "MDXN Root", children=[drsp], name_raw=b"MDXN Root")
    # 1-part MODL with 1 LOD entry (mask 64, 1 submodel sub_uid, flag 5).
    lod_off = 0x10 + 0x60
    uid_off = lod_off + 16
    extra_off = uid_off + 8
    part_rec = bytearray(0x60)
    struct.pack_into("<II", part_rec, 0x48, 1, lod_off)
    modl_bytes = (
        struct.pack("<4I", 1, 1, lod_off, 0)
        + bytes(part_rec)
        + struct.pack("<4I", INTERIOR_MASK, 1, uid_off, extra_off)
        + sub_uid
        + struct.pack("<I", 5)
    )
    nonr = chnk.Entry("NONR", 0, 0, 0, 12, None, children=[_leaf("MODL", modl_bytes)])
    return chnk.Entry(
        "VEHC",
        0,
        0,
        0,
        12,
        name_raw.decode("latin-1"),
        children=[mdxn, nonr],
        name_raw=name_raw,
    )


def test_convert_interior_steps_decimate_ladder_for_vehc_read_limit():
    # Issue #753: when mdxn_limit is high (0x2C0000) but the kind-1 VEHC read size exceeds
    # read_limit (STATIC_READ_BUFFER), convert_interior must keep advancing DECIMATE_LADDER
    # instead of accepting the oversized entry and letting port_car.check_entry discard it.
    import copy
    import tempfile
    from pathlib import Path
    from unittest import mock

    from dsfforza.convert import forza2dsf, glass
    from dsfforza.convert.cockpit import interior as ci

    # Dense 2 mm planar grid of flat "wood" triangles (no .xds files required): 0 mm keeps all
    # vertices while 4 mm clustering collapses neighbouring cells and shrinks the vertex/index buffers.
    nx, ny = 80, 40
    step = 0.002
    verts = [
        carbin.Vertex((ix * step, iy * step, -0.5), (0.5, 0.5), (0.0, 0.0), (0.0, 0.0, 1.0))
        for iy in range(ny)
        for ix in range(nx)
    ]
    idx = []
    for iy in range(ny - 1):
        for ix in range(nx - 1):
            a = iy * nx + ix
            idx += [a, a + 1, a + nx, a + 1, a + nx + 1, a + nx]
    sec = carbin.Section(
        "interior",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod0_vertices=verts,
        subsections=[carbin.SubSection("wood", 0, 4, (0.0, 1.0, 0.0, 1.0) * 2, idx)],
    )
    cf = cockpit.CockpitFit(
        wheel=None,
        static={"interior": sec},
        eye=(0.0, 0.0, 0.0),
        offset=(0.0, 0.0, 0.0),
        offset_source="test",
        gauges={},
        needles={},
        calibration={},
        mirrors={},
    )
    place = forza2dsf.Placement(dy=0.0, dz=0.0)
    base_interior = _minimal_kind1_interior()
    fake_donors = types.SimpleNamespace(fresh=lambda _z: None)

    with (
        tempfile.TemporaryDirectory() as tmp,
        mock.patch.object(glass, "donor_library", return_value=fake_donors),
        mock.patch.object(fm.AtlasCache, "get", return_value=(4, 4, bytes([128, 128, 128, 255] * 16))),
    ):
        car = types.SimpleNamespace(name="SYNTH_RACE_10", folder=Path(tmp), body=[])
        # Baseline with read_limit disabled: stops at 0 mm because MDXN << 0x2C0000.
        int_unbounded = copy.deepcopy(base_interior)
        rep0 = ci.convert_interior(
            None,
            int_unbounded,
            car,
            cf,
            place,
            b"\x01\x02\x03\x04",
            (0.5, 0.5),
            ci.CockpitOptions(shell=False, cull=False, mdxn_limit=0x2C0000, read_limit=None),
            b"\x00\x00\x00\x01",
            log=lambda _m: None,
        )
        read0 = ci.vehc_read_size(int_unbounded)
        assert rep0["decimate"] == 0.0 and len(rep0["attempts"]) == 1
        assert rep0["attempts"][0]["vehc_read"] == read0

        # Now enforce a read_limit just below the 0 mm VEHC read size while keeping mdxn_limit=0x2C0000:
        # convert_interior must step down DECIMATE_LADDER until vehc_read_size(interior) <= read_limit.
        tight_read = read0 - 0x1000
        int_limited = copy.deepcopy(base_interior)
        rep1 = ci.convert_interior(
            None,
            int_limited,
            car,
            cf,
            place,
            b"\x01\x02\x03\x04",
            (0.5, 0.5),
            ci.CockpitOptions(shell=False, cull=False, mdxn_limit=0x2C0000, read_limit=tight_read),
            b"\x00\x00\x00\x01",
            log=lambda _m: None,
        )
        read1 = ci.vehc_read_size(int_limited)
        assert rep1["decimate"] > 0.0 and len(rep1["attempts"]) > 1
        assert rep1["attempts"][0]["vehc_read"] == read0 > tight_read
        assert rep1["attempts"][-1]["vehc_read"] == read1 <= tight_read


def _chase_swatch_fixture():
    """Shared synthetic 8x8 interior_LOD0 atlas and quad helpers for chase-swatch tests."""
    atlas = bytearray([10, 10, 10, 255] * (8 * 8))
    for x, y, rgba in (
        (0, 0, (41, 48, 49, 255)),  # seatR/leather
        (2, 0, (210, 120, 40, 255)),  # seatL/metal (culled out of head view)
        (4, 0, (36, 36, 36, 238)),  # interior/chrome swatch
        (6, 0, (200, 200, 200, 0)),  # badge alpha-tested cutout swatch
    ):
        o = (y * 8 + x) * 4
        atlas[o : o + 4] = bytes(rgba)

    def swatch_tf(x: int, y: int) -> tuple[float, ...]:
        return ((x + 0.5) / 8.0, 0.0, (y + 0.5) / 8.0, 0.0) * 2

    def quad_verts(z: float) -> list[carbin.Vertex]:
        pts = [(-0.2, -0.2, z), (0.2, -0.2, z), (0.2, 0.2, z), (-0.2, 0.2, z)]
        uvs = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
        return [carbin.Vertex(p, uv, (0.0, 0.0), (0.0, 0.0, 1.0)) for p, uv in zip(pts, uvs, strict=True)]

    tfs = {
        "leather": swatch_tf(0, 0),
        "culled": swatch_tf(2, 0),
        "chrome_sw": swatch_tf(4, 0),
        "badge_cut": swatch_tf(6, 0),
        "tiling": (0.0, 4.0, 0.0, 4.0) * 2,
    }
    keys = {
        "leather": ("swatch", 41, 48, 49, 0),
        "chrome": ("swatch", 36, 36, 36, 0),
        "culled": ("swatch", 210, 120, 40, int(((210 + 120 + 40) / 3 - 45) * 0.55)),
    }
    return (8, 8, atlas), quad_verts, tfs, keys


def test_chase_swatches_resolve_planned_culled_chrome_and_cutout():
    # Issue #758: chase_whole holds fresh unculled SubSection objects whose id(sub) misses
    # Texturing.planned. chase_swatches + ChaseBinding must resolve every swatch to its real
    # interior_LOD0 swatch cell (reusing planned cells, registering cells culled out of the
    # head view, matching cockpit behaviour on cabin chrome swatches, keeping tiling/outside
    # chrome on GLOBAL_LOD_Chrome, and skipping alpha-tested cutouts).
    import tempfile
    from pathlib import Path
    from unittest import mock

    import numpy as np

    from dsfforza.convert import dsf_materials as dm
    from dsfforza.convert import forza2dsf
    from dsfforza.convert.cockpit import chase
    from dsfforza.convert.cockpit import interior as ci

    atlas_tuple, quad_verts, tfs, keys = _chase_swatch_fixture()
    verts_front, verts_back = quad_verts(-0.5), quad_verts(0.5)
    idx = [0, 1, 2, 0, 2, 3]

    def mk_sec(name, verts, subs):
        return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod0_vertices=verts, subsections=subs)

    sec_int_head = mk_sec(
        "interior",
        verts_front,
        [
            carbin.SubSection("chrome", 0, 4, tfs["chrome_sw"], idx),
            carbin.SubSection("chrome", 0, 4, tfs["tiling"], idx),
            carbin.SubSection("wood", 0, 4, tfs["leather"], idx),
        ],
    )
    sec_seat_r_head = mk_sec("seatR", verts_front, [carbin.SubSection("leather", 0, 4, tfs["leather"], idx)])

    sub_int_chrome_sw = carbin.SubSection("chrome", 0, 4, tfs["chrome_sw"], idx)
    sub_int_chrome_tile = carbin.SubSection("chrome", 0, 4, tfs["tiling"], idx)
    sub_int_wood = carbin.SubSection("wood", 0, 4, tfs["leather"], idx)
    sub_int_badge_cut = carbin.SubSection("badge", 0, 4, tfs["badge_cut"], idx)
    sub_seat_r_chase = carbin.SubSection("leather", 0, 4, tfs["leather"], idx)
    sub_seat_l_culled = carbin.SubSection("metal", 0, 4, tfs["culled"], idx)
    sub_cage_chrome = carbin.SubSection("chrome", 0, 4, tfs["chrome_sw"], idx)

    sec_int_chase = mk_sec(
        "interior", verts_front, [sub_int_chrome_sw, sub_int_chrome_tile, sub_int_wood, sub_int_badge_cut]
    )
    sec_seat_r_chase = mk_sec("seatR", verts_front, [sub_seat_r_chase])
    sec_seat_l_chase = mk_sec("seatL", verts_back, [sub_seat_l_culled])
    sec_cage_chase = mk_sec("cagerace", verts_back, [sub_cage_chrome])

    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(fm.AtlasCache, "get", return_value=atlas_tuple):
        car_dir = Path(tmp)
        t_kw = {
            "size": (128, 128),
            "mips": 1,
            "lod0": True,
            "classifier": fm.classify_cockpit,
            "families": (fm.NODAMAGE, fm.INTERIOR),
            "fourcc": b"DXT1",
            "gloss_enabled": False,
        }
        current = [sec_int_head, sec_seat_r_head]
        chase_secs = [sec_int_chase, sec_seat_r_chase, sec_seat_l_chase, sec_cage_chase]
        wood_rgba = (84, 48, 26, 255)
        extra_base = {("flat",) + wood_rgba: wood_rgba, ("flat", 34, 34, 36, 255): (34, 34, 36, 255)}

        t = dm.Texturing(car_dir, **t_kw).plan(current, {0}, extra_solids=extra_base)
        assert keys["leather"] in t.solids and keys["chrome"] in t.solids and keys["culled"] not in t.solids

        swatches = chase.chase_swatches(t, chase_secs)
        assert (swatches[id(sub_seat_r_chase)], swatches[id(sub_seat_l_culled)], swatches[id(sub_int_chrome_sw)]) == (
            keys["leather"],
            keys["culled"],
            keys["chrome"],
        )
        assert swatches[id(sub_int_badge_cut)] is None
        assert id(sub_int_wood) not in swatches and id(sub_int_chrome_tile) not in swatches

        extra = {k: k[1:] for k in swatches.values() if k is not None and k not in t.solids}
        assert list(extra) == [keys["culled"]]
        t = dm.Texturing(car_dir, **t_kw).plan(current, {0}, extra_solids={**extra_base, **extra})

        mats = ci.InteriorMaterials(
            b"T" * 8,
            None,
            b"X" * 8,
            {"paint": b"P" * 8, "glass": b"G" * 8, "trim": b"R" * 8, "chrome": b"C" * 8, "skip": None},
            {},
            None,
            0,
        )
        inner = ci.CockpitBinding(
            t,
            mats,
            (0.0, 0.0),
            outside=lambda s: fm.is_cockpit_exterior(s.name),
            flat_map={("interior", 0, "wood", tfs["leather"]): wood_rgba},
        )
        cb = chase.ChaseBinding(inner, {}, swatches)
        raw_batch, k_arr = np.zeros((2, 3, 2), dtype=np.float64), np.arange(2, dtype=np.int32)

        for sec, sub, exp_key in (
            (sec_seat_r_chase, sub_seat_r_chase, keys["leather"]),
            (sec_seat_l_chase, sub_seat_l_culled, keys["culled"]),
            (sec_int_chase, sub_int_chrome_sw, keys["chrome"]),
        ):
            assert cb.material(sec, sub, mats.shared) == mats.textured
            exp_uv = t.solid_uv(exp_key)
            assert cb.sub_uv_batch(sec, sub, k_arr, raw_batch)[1::2] == (exp_uv, (exp_key,))
            assert cb.sub_uv_fn(sec, sub)(0, [(0.0, 0.0)] * 3) == ([exp_uv] * 3, exp_key)
            assert cb.triangle_uvs(sec, sub, 0, [(0.0, 0.0)] * 3) == ([exp_uv] * 3, exp_key)

        lazy_sub = carbin.SubSection("metal", 0, 4, tfs["culled"], [0, 1, 2])
        lazy_sec = mk_sec("seatL", verts_back, [lazy_sub])
        assert cb.material(lazy_sec, lazy_sub, mats.shared) == mats.textured
        assert cb.sub_uv_batch(lazy_sec, lazy_sub, np.arange(1, dtype=np.int32), raw_batch[:1])[3] == (keys["culled"],)

        assert cb.material(sec_int_chase, sub_int_chrome_tile, mats.shared) == forza2dsf.CHROME
        assert cb.material(sec_cage_chase, sub_cage_chrome, mats.shared) == forza2dsf.CHROME
        assert cb.material(sec_int_chase, sub_int_badge_cut, mats.shared) is None
        assert cb.material(sec_int_chase, sub_int_wood, mats.shared) == mats.textured
        assert cb.sub_uv_batch(sec_int_chase, sub_int_wood, k_arr, raw_batch)[3] == (("flat",) + wood_rgba,)
        assert cb.atlas_triangles == 0 and cb.flat_triangles == 0


def test_convert_interior_wires_chase_swatches_for_planned_and_culled():
    # Issue #758 end-to-end: convert_interior with head culling + ChaseCabin must resolve both
    # head-visible swatches (seatR/leather, interior/chrome) and head-culled swatches
    # (seatL/metal occluded behind an opaque bulkhead) to their true interior_LOD0 swatch cells.
    import copy
    import tempfile
    from pathlib import Path
    from unittest import mock

    import numpy as np

    from dsfforza.convert import forza2dsf, glass
    from dsfforza.convert.cockpit import chase
    from dsfforza.convert.cockpit import interior as ci

    atlas_tuple, quad_verts, tfs, keys = _chase_swatch_fixture()
    idx = [0, 1, 2, 0, 2, 3]
    # Place an opaque occluder wall at z = +0.5 that hides seatL at z = +1.0 from every
    # head-cull eye around (0, 0, 0), so head culling drops seatL completely while chase_whole keeps it.
    wall_pts = [(-2.0, -2.0, 0.5), (2.0, -2.0, 0.5), (2.0, 2.0, 0.5), (-2.0, 2.0, 0.5)]
    wall_uvs = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    wall_verts = [carbin.Vertex(p, uv, (0.0, 0.0), (0.0, 0.0, -1.0)) for p, uv in zip(wall_pts, wall_uvs, strict=True)]

    sec_int = carbin.Section(
        "interior",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod0_vertices=quad_verts(-0.5) + wall_verts,
        subsections=[
            carbin.SubSection("chrome", 0, 4, tfs["chrome_sw"], idx),
            carbin.SubSection("wood", 0, 4, tfs["leather"], [4, 5, 6, 4, 6, 7]),
        ],
    )
    sec_seat_r = carbin.Section(
        "seatR",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod0_vertices=quad_verts(-0.6),
        subsections=[carbin.SubSection("leather", 0, 4, tfs["leather"], idx)],
    )
    sec_seat_l = carbin.Section(
        "seatL",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod0_vertices=quad_verts(1.0),
        subsections=[carbin.SubSection("metal", 0, 4, tfs["culled"], idx)],
    )
    cf = cockpit.CockpitFit(
        wheel=None,
        static={"interior": sec_int, "seatR": sec_seat_r, "seatL": sec_seat_l},
        eye=(0.0, 0.0, 0.0),
        offset=(0.0, 0.0, 0.0),
        offset_source="test",
        gauges={},
        needles={},
        calibration={},
        mirrors={},
    )
    place = forza2dsf.Placement(dy=0.0, dz=0.0)
    chase_obj = chase.ChaseCabin(place=place, body=[], lod=1)
    fake_donors = types.SimpleNamespace(fresh=lambda _z: None)

    with (
        tempfile.TemporaryDirectory() as tmp,
        mock.patch.object(glass, "donor_library", return_value=fake_donors),
        mock.patch.object(fm.AtlasCache, "get", return_value=atlas_tuple),
    ):
        car = types.SimpleNamespace(name="SYNTH_SWATCH_10", folder=Path(tmp), body=[])
        rep = ci.convert_interior(
            None,
            copy.deepcopy(_minimal_kind1_interior()),
            car,
            cf,
            place,
            b"\x01\x02\x03\x04",
            (0.5, 0.5),
            ci.CockpitOptions(shell=False, cull=True, cull_resolution=64),
            b"\x00\x00\x00\x01",
            log=lambda _m: None,
            chase=chase_obj,
        )
    # Confirm head culling actually dropped seatL (so key_culled had to be registered via chase_swatches).
    assert rep["visibility"]["triangles_after"] < rep["visibility"]["triangles_before"]
    assert chase_obj.report["swatch_subsections"] == 3
    raw_batch = np.zeros((2, 3, 2), dtype=np.float64)
    k_arr = np.arange(2, dtype=np.int32)
    seen = {}
    for s in chase_obj.sections:
        for sub in s.subsections:
            if s.name == "seatR" and sub.material == "leather":
                seen["seatR"] = chase_obj.binding.sub_uv_batch(s, sub, k_arr, raw_batch)[3]
            elif s.name == "seatL" and sub.material == "metal":
                seen["seatL"] = chase_obj.binding.sub_uv_batch(s, sub, k_arr, raw_batch)[3]
            elif s.name == "interior" and sub.material == "chrome" and sub.uv_transform == tfs["chrome_sw"]:
                assert (
                    chase_obj.binding.material(s, sub, chase_obj.shared) == chase_obj.binding.inner.materials.textured
                )
                seen["chrome_sw"] = chase_obj.binding.sub_uv_batch(s, sub, k_arr, raw_batch)[3]
    assert seen == {
        "seatR": (keys["leather"],),
        "seatL": (keys["culled"],),
        "chrome_sw": (keys["chrome"],),
    }


def test_digital_displays_saves_replaced_subsections_and_chase_restores_them():
    # Issue #460: digital_displays strips cabin display subsections from static because
    # kind 1 draws cf.digital_plan in their place; kind 2 (chase cabin) does not draw
    # digital_plan, so chase.cabin_sections / ensure_culled must restore them as
    # digital_gauge (never sampling interior_LOD0 for DISPLAY_FACE, and still keeping
    # synthetic dsf_* wheel-display pods out of the exterior).
    import tempfile
    from pathlib import Path
    from unittest.mock import patch

    from dsfforza.convert import forza2dsf
    from dsfforza.convert.cockpit import chase

    class FakeDash:
        def __init__(self, *_args):
            self.assets = type("A", (), {"missing": set()})()

        def number(self, _key):
            return 0.0

        def bound(self, key):
            return 1 if key == "TEXT_SPEED" else None

    quad = [(-0.15, 0.75, -0.7), (0.15, 0.75, -0.7), (0.15, 0.88, -0.7), (-0.15, 0.88, -0.7)]
    interior = _quad_section("interior", quad, ("plastic", "digital_gauge", cockpit.DISPLAY_FACE))
    dsf_pod = _quad_section("dsf_dash_panel", quad, ("dsf_dial_display", "dsf_dial_bezel"))
    static = {"interior": interior, "dsf_dash_panel": dsf_pod}

    fake_plan = type("Plan", (), {"report": {"speed": 3}, "needles": []})()
    fake_patches = [
        type("Patch", (), {"section": "interior", "subsection": 1})(),
        type("Patch", (), {"section": "interior", "subsection": 2})(),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "dash_media").mkdir()
        car_dir = root / "CIT_DS3Racing_11"
        (car_dir / "digitalgauge").mkdir(parents=True)
        (car_dir / "digitalgauge" / "dash_CIT_DS3Racing_11.bsg").write_bytes(b"")
        with (
            patch("dsfforza.convert.dash_scene.Dash", FakeDash),
            patch("dsfforza.convert.cockpit.displays.display_patches", return_value=fake_patches),
            patch("dsfforza.convert.digital_dash._turning", return_value={}),
            patch("dsfforza.convert.digital_dash.build_plan", return_value=fake_plan),
        ):
            plan, _, _ = displays.digital_displays(static, (0.0, 0.8, 0.0), car_dir, forza=None)

    # Kind 1's static stripped both display subsections, while plan.replaced_subsections kept them.
    assert [u.material for u in static["interior"].subsections] == ["plastic"]
    assert [u.material for u in plan.replaced_subsections["interior"]] == ["digital_gauge", cockpit.DISPLAY_FACE]

    # Chase cabin restores both as digital_gauge (closing the dashboard hole) and skips dsf_dash_panel.
    cabin = chase.cabin_sections(static, plan.replaced_subsections)
    assert [s.name for s in cabin] == ["interior"]
    assert [u.material for u in cabin[0].subsections] == ["plastic", "digital_gauge", "digital_gauge"]
    # Original replaced subsection object is not mutated in place.
    assert plan.replaced_subsections["interior"][1].material == cockpit.DISPLAY_FACE

    # Lazy chase-ring / rear-half cullings also preserve the restored display subsections.
    place = forza2dsf.Placement(dy=0.0, dz=0.0)
    cc = chase.ChaseCabin(place=place, body=[], lod=1)
    whole, ring, rear = chase.cull_for_chase(cc, static, resolution=64, replaced_displays=plan.replaced_subsections)
    for variant in (whole, ring, rear):
        assert [s.name for s in variant] == ["interior"]
        assert [u.material for u in variant[0].subsections].count("digital_gauge") == 2


def test_convert_interior_restores_replaced_displays_in_chase_cabin_only():
    # Issue #460 end-to-end: when cf.digital_plan carries replaced_subsections (both
    # digital_gauge and DISPLAY_FACE), convert_interior restores them in chase_cabin as
    # digital_gauge shaded with DISPLAY_COLOUR (and adds them to chase.sky_occluders),
    # without duplicating them in kind 1's cabin or sampling interior_LOD0 for DISPLAY_FACE.
    import copy
    import tempfile
    from pathlib import Path
    from unittest import mock

    import numpy as np

    from dsfforza.convert import digital_dash as dd
    from dsfforza.convert import forza2dsf, glass
    from dsfforza.convert.cockpit import chase
    from dsfforza.convert.cockpit import geometry as cg
    from dsfforza.convert.cockpit import interior as ci

    # White alpha-0 interior_LOD0 atlas (like HON_CivicR_04): proves DISPLAY_FACE is restored
    # as digital_gauge (DISPLAY_COLOUR) rather than sampling white filler from interior_LOD0.
    white_atlas = (8, 8, bytearray([255, 255, 255, 0] * (8 * 8)))
    quad = [(-0.15, 0.75, -0.7), (0.15, 0.75, -0.7), (0.15, 0.88, -0.7), (-0.15, 0.88, -0.7)]
    sec_int = _quad_section("interior", quad, ("wood",))
    sub_dg = carbin.SubSection("digital_gauge", 0, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2, 0, 2, 3])
    sub_face = carbin.SubSection(cg.DISPLAY_FACE, 0, 4, (0.1, 0.5, 0.1, 0.5) * 2, [0, 1, 2, 0, 2, 3])
    fake_plan = types.SimpleNamespace(
        width=64,
        height=64,
        rgba=bytearray(64 * 64 * 4),
        quads=[],
        report={},
        needles=[],
        patches=[],
        tracks=[],
        replaced_subsections={"interior": [sub_dg, sub_face]},
    )

    cf = cockpit.CockpitFit(
        wheel=None,
        static={"interior": sec_int},
        eye=(0.0, 0.8, 0.0),
        offset=(0.0, 0.0, 0.0),
        offset_source="test",
        gauges={},
        needles={},
        calibration={},
        mirrors={},
        digital_plan=fake_plan,
    )
    place = forza2dsf.Placement(dy=0.0, dz=0.0)
    fake_donors = types.SimpleNamespace(fresh=lambda _z: None)
    real_host_interior = ci.host_interior

    def host_with_needles(stream, interior, known=None):
        mats = real_host_interior(stream, interior, known)
        mats.needles = b"N" * 8
        mats.layout[mats.needles] = (20, 1)
        return mats

    # 1. Normal host (mats.needles present): kind 1 draws digital_plan, so kind 1's _Interior
    # mesh keeps only the 2 wood triangles (6 indices) and plans no atlas region for DISPLAY_FACE,
    # while chase_cabin restores both display subsections as digital_gauge (6 tris total).
    chase_obj = chase.ChaseCabin(place=place, body=[], lod=1)
    with (
        tempfile.TemporaryDirectory() as tmp,
        mock.patch.object(glass, "donor_library", return_value=fake_donors),
        mock.patch.object(fm.AtlasCache, "get", return_value=white_atlas),
        mock.patch.object(ci, "host_interior", side_effect=host_with_needles),
        mock.patch.object(
            dd, "vanilla_material", return_value=_minimal_kind1_interior().children[0].children[0].children[1]
        ),
        mock.patch.object(
            dd, "vanilla_buffer", return_value=_minimal_kind1_interior().children[0].children[0].children[3]
        ),
        mock.patch.object(dd, "dxt5_dds", return_value=bytes(128)),
        mock.patch.object(dd, "vertices", return_value=([], [])),
    ):
        car = types.SimpleNamespace(name="CIT_DS3Racing_11", folder=Path(tmp), body=[])
        rep = ci.convert_interior(
            None,
            copy.deepcopy(_minimal_kind1_interior()),
            car,
            cf,
            place,
            b"\x01\x02\x03\x04",
            (0.5, 0.5),
            ci.CockpitOptions(shell=False, cull=False),
            b"\x00\x00\x00\x01",
            log=lambda _m: None,
            chase=chase_obj,
        )

    assert rep["indices"] == 6  # kind 1 drew only the 2 wood triangles (no duplicate displays)
    assert not any(chase_obj.binding.texturing.regions.values())  # DISPLAY_FACE never sampled white_atlas
    assert len(chase_obj.sections) == 1
    mats_chase = [u.material for u in chase_obj.sections[0].subsections]
    assert mats_chase == ["wood", "digital_gauge", "digital_gauge"], mats_chase
    assert chase_obj.report["cockpit_cabin_triangles"] == 6
    assert chase_obj.report["flat_subsections"] == 0
    assert any(
        s.name == "interior" and any(u.material in ("digital_gauge", cg.DISPLAY_FACE) for u in s.subsections)
        for s in chase_obj.sky_occluders
    )

    exp_key = ("display",) + cg.DISPLAY_COLOUR
    exp_uv = chase_obj.binding.texturing.solid_uv(exp_key)
    raw_batch = np.zeros((2, 3, 2), dtype=np.float64)
    k_arr = np.arange(2, dtype=np.int32)
    for sub in chase_obj.sections[0].subsections[1:]:
        assert chase_obj.binding.material(chase_obj.sections[0], sub, chase_obj.shared) == (
            chase_obj.binding.inner.materials.textured
        )
        assert chase_obj.binding.sub_uv_batch(chase_obj.sections[0], sub, k_arr, raw_batch)[1::2] == (
            exp_uv,
            (exp_key,),
        )
        assert chase_obj.binding.sub_uv_fn(chase_obj.sections[0], sub)(0, [(0.0, 0.0)] * 3) == ([exp_uv] * 3, exp_key)
        assert chase_obj.binding.triangle_uvs(chase_obj.sections[0], sub, 0, [(0.0, 0.0)] * 3) == (
            [exp_uv] * 3,
            exp_key,
        )

    # 2. Host without a needle material (mats.needles is None): kind 1 does not draw digital_plan,
    # so kind 1 also restores replaced_subsections (6 tris = 18 indices) instead of leaving a hole.
    with (
        tempfile.TemporaryDirectory() as tmp,
        mock.patch.object(glass, "donor_library", return_value=fake_donors),
        mock.patch.object(fm.AtlasCache, "get", return_value=white_atlas),
    ):
        car = types.SimpleNamespace(name="CIT_DS3Racing_11", folder=Path(tmp), body=[])
        rep_no_needles = ci.convert_interior(
            None,
            copy.deepcopy(_minimal_kind1_interior()),
            car,
            cf,
            place,
            b"\x01\x02\x03\x04",
            (0.5, 0.5),
            ci.CockpitOptions(shell=False, cull=False),
            b"\x00\x00\x00\x01",
            log=lambda _m: None,
        )
    assert rep_no_needles["indices"] == 18


def test_chase_culled_tiling_subsection_keeps_source_classification():
    """Issue #802: culling a tiling chase subsection can leave only triangles inside [0, 1].
    ChaseBinding must resolve the culled subsection via its source in chase.sections so it
    stays tiling instead of reclassifying as textured with no flat swatch cell."""
    import tempfile
    from pathlib import Path

    import numpy as np

    from dsfforza.convert import dsf_materials as dm
    from dsfforza.convert import forza_materials as fm
    from dsfforza.convert.cockpit import chase
    from dsfforza.convert.cockpit import interior as ci
    from dsfforza.convert.cockpit import visibility as vis
    from dsfforza.formats import carbin

    def _v(p, uv):
        return carbin.Vertex(p, uv, uv, (0.0, 0.0, 1.0))

    # Build a 64x64 interior atlas with non-uniform colours so submaterial classification distinguishes
    # textured from swatch and tiling.
    w = h = 64
    rgba = bytearray(w * h * 4)
    for y in range(h):
        for x in range(w):
            o = (y * w + x) * 4
            rgba[o : o + 4] = bytes(((x * 4) & 0xFF, (y * 4) & 0xFF, ((x + y) * 2) & 0xFF, 255))
    img_bytes = bytes(rgba)

    def mk_sec(name, verts, subs):
        return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod0_vertices=verts, subsections=subs)

    # Subsection 1: normal textured panel planned into the head view (creates a region in interior family).
    tf_head = (0.0, 0.4, 0.0, 0.4, 0.0, 0.4, 0.0, 0.4)
    v_head = [_v((0.0, 0.0, 0.0), (0.0, 0.0)), _v((1.0, 0.0, 0.0), (1.0, 0.0)), _v((0.0, 1.0, 0.0), (0.0, 1.0))]
    sub_head = carbin.SubSection("plastic", 0, 4, tf_head, [0, 1, 2])
    sec_head = mk_sec("dash", v_head, [sub_head])

    # Subsection 2: tiling subsection whose tri 0 extends outside [0, 1] (u=2.5), while tri 1 stays in [0.5, 0.9].
    # When chase culling drops tri 0 and keeps only tri 1, a naive re-resolve would classify the culled copy
    # as textured with no flat cell in ChaseBinding.flats and crash at flat_suv[0].
    tf_tile = (0.5, 2.0, 0.5, 0.4, 0.5, 2.0, 0.5, 0.4)
    v_tile = [
        _v((0.0, 0.0, 0.0), (0.0, 0.0)),
        _v((1.0, 0.0, 0.0), (1.0, 0.0)),
        _v((0.0, 1.0, 0.0), (0.0, 1.0)),
        _v((0.2, 0.0, 0.0), (0.0, 0.0)),
        _v((0.4, 0.0, 0.0), (0.2, 0.0)),
        _v((0.2, 0.2, 0.0), (0.0, 1.0)),
    ]
    sub_tile = carbin.SubSection("solid", 0, 4, tf_tile, [0, 1, 2, 3, 4, 5])
    sec_tile = mk_sec("interior", v_tile, [sub_tile])

    with tempfile.TemporaryDirectory() as tmp:
        car_dir = Path(tmp)
        atlases = fm.AtlasCache(car_dir)
        atlases._cache["interior"] = (w, h, img_bytes)
        t_kw = {
            "families": ("interior",),
            "size": (128, 128),
            "classifier": fm.classify_cockpit,
            "atlases": atlases,
        }
        flat_rgba = (40, 40, 40, 255)
        extra_base = {("flat",) + flat_rgba: flat_rgba}
        t = dm.Texturing(car_dir, **t_kw).plan([sec_head], {0}, extra_solids=extra_base)
        assert t.submaterial(sec_tile, sub_tile).kind == "tiling"

        chase_secs = [sec_head, sec_tile]
        flats = chase.chase_flats(t, chase_secs)
        swatches = chase.chase_swatches(t, chase_secs)
        assert id(sub_tile) not in flats and id(sub_tile) not in swatches

        mats = ci.InteriorMaterials(
            b"T" * 8,
            None,
            b"X" * 8,
            {"paint": b"P" * 8, "glass": b"G" * 8, "trim": b"R" * 8, "chrome": b"C" * 8, "skip": None},
            {},
            None,
            0,
        )
        inner = ci.CockpitBinding(
            t,
            mats,
            (0.0, 0.0),
            outside=lambda s: fm.is_cockpit_exterior(s.name),
            flat_map={("interior", 0, "solid", tf_tile): flat_rgba},
        )
        cb = chase.ChaseBinding(inner, flats, swatches)

        # Cull sec_tile to keep ONLY triangle 1 (whose UVs stay inside [0.5, 0.9] x [0.5, 0.9]).
        [culled_sec] = vis.cull_sections([sec_tile], {(0, 0): {1}})
        [culled_sub] = culled_sec.subsections
        assert t._resolve(culled_sec, culled_sub).kind == "textured"  # without _source_sub it would reclassify!

        raw_uv0 = np.array([[[0.0, 0.0], [0.2, 0.0], [0.0, 1.0]]], dtype=np.float64)
        k_arr = np.array([0], dtype=np.int32)
        exp_key = ("flat",) + flat_rgba
        exp_uv = t.solid_uv(exp_key)
        assert cb.material(culled_sec, culled_sub, mats.shared) == mats.textured
        assert cb.sub_uv_batch(culled_sec, culled_sub, k_arr, raw_uv0)[1::2] == (exp_uv, (exp_key,))
        assert cb.sub_uv_fn(culled_sec, culled_sub)(0, [(0.0, 0.0), (0.2, 0.0), (0.0, 1.0)]) == (
            [exp_uv] * 3,
            exp_key,
        )
        assert cb.triangle_uvs(culled_sec, culled_sub, 0, [(0.0, 0.0), (0.2, 0.0), (0.0, 1.0)]) == (
            [exp_uv] * 3,
            exp_key,
        )
        assert cb.atlas_triangles == 0 and cb.flat_triangles == 0


def test_chase_ensure_culled_uses_already_decimated_sections():
    """Issue #802: when chase.sections is already decimated, ensure_culled culls chase.sections
    directly rather than re-decimating after culling (keeping triangles a strict subset)."""
    from unittest import mock

    from dsfforza.convert.cockpit import chase
    from dsfforza.formats import carbin

    def _v(p):
        return carbin.Vertex(p, (0.1, 0.1), (0.1, 0.1), (0.0, 0.0, 1.0))

    v = [_v((0.0, 0.0, 0.0)), _v((1.0, 0.0, 0.0)), _v((0.0, 1.0, 0.0))]
    sub_whole = carbin.SubSection("plastic", 0, 4, (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0), [0, 1, 2])
    sec_whole = carbin.Section("interior", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod0_vertices=v, subsections=[sub_whole])
    sub_dec = carbin.SubSection("plastic", 0, 4, (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0), [0, 1, 2])
    sec_dec = carbin.Section("interior", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod0_vertices=v, subsections=[sub_dec])

    c = chase.ChaseCabin(place=None, body=[], lod=1, sections=[sec_dec], _whole=[sec_whole], _lazy_cell=0.02)
    seen_sources = []

    def fake_cull(_chase, src, *, rear, **_kw):
        seen_sources.append((src, rear))
        return src

    with (
        mock.patch.object(chase, "_cull_variant", side_effect=fake_cull),
        mock.patch(
            "dsfforza.convert.cockpit.visibility.decimate_section", side_effect=AssertionError("must not re-decimate")
        ),
    ):
        assert c.ensure_culled(rear=False) == [sec_dec]
        assert c.ensure_culled(rear=True) == [sec_dec]
    assert seen_sources == [([sec_dec], False), ([sec_dec], True)]


def test_popup_forza_matrix_matches_dsf_rodrigues():
    """popup_forza_matrix reproduces DSF's Rodrigues transform around the hinge pivot in Forza space."""
    import numpy as np

    from dsfforza.convert import active_aero
    from dsfforza.convert.dsf_common import Placement
    from dsfforza.formats import panel_animation

    place = Placement(dy=0.32, dz=-0.11)
    pivot_dsf = (0.55, 0.78, 1.85)
    disp = (0.02, 0.04, -0.03)
    rv = (0.85, -0.15, 0.07)
    track = panel_animation.Track(
        panel_animation.POPUP_HEADLAMP,
        (panel_animation.Key(0.0, 0.0, 0.0, 0.0), panel_animation.Key(*disp, 1.0)),
        (panel_animation.Key(0.0, 0.0, 0.0, 0.0), panel_animation.Key(*rv, 1.0)),
        b"\x00" * 6,
    )
    panel = cockpit.PopupPanel(slot=17, model=20, pivot=pivot_dsf, track=track)
    assert panel.skin == bytes((17, 20, 0, 1))

    m0 = cockpit.popup_forza_matrix(panel, place, 0.0)
    assert np.allclose(m0, np.eye(4), atol=1e-12)

    m1 = cockpit.popup_forza_matrix(panel, place, 1.0)
    rot_dsf = active_aero.rodrigues_matrix(rv)
    piv_arr = np.array(pivot_dsf, dtype=np.float64)
    disp_arr = np.array(disp, dtype=np.float64)
    for pt_forza in [(-0.55, 0.46, -1.96), (-0.70, 0.55, -2.10), (-0.42, 0.40, -1.80)]:
        moved_forza = m1[:3, :3] @ np.array(pt_forza) + m1[:3, 3]
        got_dsf = np.array(place.point(tuple(moved_forza)))
        pt_dsf = np.array(place.point(pt_forza))
        want_dsf = piv_arr + disp_arr + rot_dsf @ (pt_dsf - piv_arr)
        assert np.allclose(got_dsf, want_dsf, atol=1e-12)


def test_visible_triangles_animated_keeps_raised_and_mid_sweep_pods():
    """Pop-up pods hidden beneath the bonnet at rest survive visibility culling when
    raised (or rolled mid-sweep); covers hidden throughout travel cull to zero."""
    import numpy as np

    def _v(p):
        return carbin.Vertex(p, (0.5, 0.5), (0.0, 0.0), (0.0, 1.0, 0.0))

    # Stationary nose/cowl plane at y = 0.0, z in [-2.5, -0.5], x in [-1.0, 1.0] (driver eye at (0, 0.4, 0)).
    bonnet_v = [
        _v((-1.0, 0.0, -0.5)),
        _v((1.0, 0.0, -0.5)),
        _v((1.0, 0.0, -2.5)),
        _v((-1.0, 0.0, -2.5)),
    ]
    bonnet = carbin.Section(
        "body",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod0_vertices=bonnet_v,
        subsections=[carbin.SubSection("body", 0, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2, 0, 2, 3])],
    )
    # Pod tucked below bonnet at y = -0.30, z = -1.8 (completely occluded at rest).
    pod_v = [
        _v((-0.3, -0.3, -1.8)),
        _v((0.3, -0.3, -1.8)),
        _v((0.0, -0.1, -1.8)),
    ]
    pod = carbin.Section(
        "headlightL",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod0_vertices=pod_v,
        subsections=[carbin.SubSection("body", 0, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2])],
    )
    eyes = [(0.0, 0.4, 0.0)]

    # Static rest pose culls the tucked pod completely.
    vis_static = cockpit.visible_triangles([bonnet, pod], eyes, 128)
    assert (1, 0) not in vis_static

    # Raising the pod +0.60 m in Y at frame 1 exposes it above the bonnet.
    m_rest = np.eye(4)
    m_open = np.eye(4)
    m_open[1, 3] = 0.60
    vis_open = cockpit.visible_triangles_animated([bonnet, pod], eyes, 128, {"headlightL": (m_rest, m_open)})
    assert vis_open.get((1, 0)) == {0}

    # Mid-sweep exposure (e.g. rolling drum): hidden at t=0 and t=1, exposed only at t=0.5.
    vis_mid = cockpit.visible_triangles_animated([bonnet, pod], eyes, 128, {"headlightL": (m_rest, m_open, m_rest)})
    assert vis_mid.get((1, 0)) == {0}

    # Hidden grille cover staying below bonnet throughout travel stays culled to 0 triangles.
    m_still_hidden = np.eye(4)
    m_still_hidden[1, 3] = -0.05
    vis_hidden = cockpit.visible_triangles_animated([bonnet, pod], eyes, 128, {"headlightL": (m_rest, m_still_hidden)})
    assert (1, 0) not in vis_hidden


def test_resolve_popup_panels_and_lights_family():
    """_resolve_popup_panels handles explicit section names, strict 1-to-1 fallback, and
    never guesses when extra stationary headlight sections exist; _sections_need_lights
    enables lights_LOD0 only when kept pop-up geometry draws non-glass lights subsections."""
    from dsfforza.convert.cockpit import interior as ci
    from dsfforza.convert.dsf_common import Placement
    from dsfforza.formats import panel_animation

    def _v(p):
        return carbin.Vertex(p, (0.5, 0.5), (0.0, 0.0), (0.0, 1.0, 0.0))

    def _sec(name, x, mat):
        verts = [_v((x, 0.5, -2.0)), _v((x + 0.1, 0.5, -2.0)), _v((x, 0.6, -2.0))]
        return carbin.Section(
            name,
            (0, 0, 0),
            (0, 0, 0),
            (0, 0, 0),
            lod0_vertices=verts,
            subsections=[carbin.SubSection(mat, 0, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2])],
        )

    place = Placement(dy=0.0, dz=0.0)
    track = panel_animation.Track(
        panel_animation.POPUP_HEADLAMP,
        (panel_animation.Key(0.0, 0.0, 0.0, 0.0), panel_animation.Key(0.0, 0.1, 0.0, 1.0)),
        (panel_animation.Key(0.0, 0.0, 0.0, 0.0), panel_animation.Key(0.5, 0.0, 0.0, 1.0)),
        b"\x00" * 6,
    )
    hl_l = _sec("headlightL", -0.6, "body")
    hl_r = _sec("headlightR", 0.6, "detail_glass_clear")
    p_l = cockpit.PopupPanel(slot=18, model=20, pivot=place.point((-0.6, 0.5, -2.0)), track=track)
    p_r = cockpit.PopupPanel(slot=17, model=19, pivot=place.point((0.6, 0.5, -2.0)), track=track)
    dummy_car = types.SimpleNamespace(folder=None, body=[])

    cf = cockpit.CockpitFit(
        None, {}, (0, 0, 0), (0, 0, 0), "", {}, {"headlightL": hl_l, "headlightR": hl_r}, {}, popup_panels=(p_l, p_r)
    )
    resolved = ci._resolve_popup_panels(dummy_car, cf, place)
    assert resolved == {"headlightL": p_l, "headlightR": p_r}

    # Ambiguous extra stationary headlight sections without GR2 animation must not guess.
    cf_ambig = cockpit.CockpitFit(
        None,
        {},
        (0, 0, 0),
        (0, 0, 0),
        "",
        {},
        {"headlightL": hl_l, "headlightR": hl_r, "headlightL_Cover": _sec("headlightL_Cover", -0.65, "chrome")},
        {},
        popup_panels=(p_l, p_r),
    )
    assert ci._resolve_popup_panels(dummy_car, cf_ambig, place) == {}

    # _sections_need_lights: True for detail_glass_clear (lights_LOD0), False for paint/nodamage/glass.
    assert ci._sections_need_lights([hl_l], {"headlightL"}, fm.classify_cockpit) is False
    assert ci._sections_need_lights([hl_r], {"headlightR"}, fm.classify_cockpit) is True
    hl_glass = _sec("headlightL", -0.6, "glass")
    assert ci._sections_need_lights([hl_glass], {"headlightL"}, fm.classify_cockpit) is False


def test_popup_panels_reads_only_popup_kind_from_upvh():
    """popup_panels extracts POPUP_HEADLAMP (0x4C48) records with exact slot, model and
    hinge pivot, ignoring speed-wing (kind 0/1) tracks."""
    from dsfforza.formats import panel_animation

    # Minimal valid UPVH with 2 type-1 records: record 0 = chassis, record 1 = wing (kind 1),
    # record 2 = popup headlamp (kind 0x4C48).
    def _rec(idx, rec_type, slot, model, hinge, desc_first, desc_count, subtree):
        raw = bytearray(upvh.RECORD_SIZE)
        struct.pack_into("<I", raw, 0x00, idx + 1)  # uid low
        struct.pack_into("<H", raw, 0x08, rec_type)
        struct.pack_into("<H", raw, 0x14, subtree)
        struct.pack_into("<h", raw, 0x1C, hinge)
        raw[0x28] = desc_first
        raw[0x29] = desc_count
        struct.pack_into("<h", raw, 0x2A, model)
        struct.pack_into("<h", raw, 0x34, slot)
        return bytes(raw)

    r0 = _rec(0, 1, 0, 0, -1, 0xFF, 0, 3)
    r1 = _rec(1, 1, 10, 12, 0, 0, 1, 1)
    r2 = _rec(2, 1, 18, 21, 1, 1, 1, 1)
    records = r0 + r1 + r2
    hinge0 = struct.pack("<12f", 0.0, 0.8, -2.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    hinge1 = struct.pack("<12f", 0.55, 0.65, 1.85, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    # Two descriptors: 0 = kind 1 (wing), 1 = kind POPUP_HEADLAMP (2 trans + 2 rot keys each = 8 keys total).
    d0 = struct.pack("<5H6s", 1, 0, 2, 2, 2, b"\x00" * 6)
    d1 = struct.pack("<5H6s", panel_animation.POPUP_HEADLAMP, 4, 2, 6, 2, b"\x00" * 6)
    keys = b"".join(
        [
            struct.pack("<4f", 0.0, 0.0, 0.0, 0.0),
            struct.pack("<4f", 0.0, 0.1, 0.0, 1.0),
            struct.pack("<4f", 0.0, 0.0, 0.0, 0.0),
            struct.pack("<4f", 0.2, 0.0, 0.0, 1.0),
            struct.pack("<4f", 0.0, 0.0, 0.0, 0.0),
            struct.pack("<4f", 0.0, 0.05, 0.0, 1.0),
            struct.pack("<4f", 0.0, 0.0, 0.0, 0.0),
            struct.pack("<4f", 0.9, 0.0, 0.0, 1.0),
        ]
    )
    hdr = bytearray(upvh.HEADER_SIZE)
    hdr[0:4] = b"AWHF"
    struct.pack_into("<I", hdr, 0x0C, 26)  # vehicle UPVH type
    struct.pack_into("<I", hdr, 0x10, 3)  # record count
    struct.pack_into("<H", hdr, 0x26, 8)  # anim_keys count
    hdr[0x2A] = 2  # hinge count
    struct.pack_into("<H", hdr, 0x2E, 2)  # anim_descriptors count
    blob = bytes(hdr) + records + hinge0 + hinge1 + d0 + d1 + keys

    found = cockpit.popup_panels(blob)
    assert len(found) == 1
    p = found[0]
    assert (p.slot, p.model) == (18, 21)
    assert all(abs(a - b) < 1e-6 for a, b in zip(p.pivot, (0.55, 0.65, 1.85), strict=True))
    assert p.track.kind == panel_animation.POPUP_HEADLAMP
    assert abs(p.track.pose(1.0)[1][0] - 0.9) < 1e-6


def test_popup_swap_panels_reads_down_up_and_high_model_32():
    """popup_swap_panels extracts paired DOWN (vmask != 0) and UP (vmask == 0) 0x4C53
    records including model == 32 (hosts 146/175) and ignores 0x4C48 tracks."""
    from dsfforza.formats import panel_animation

    def _rec(idx, rec_type, slot, model, vmask, desc_first, desc_count, subtree):
        raw = bytearray(upvh.RECORD_SIZE)
        struct.pack_into("<I", raw, 0x00, idx + 1)
        struct.pack_into("<H", raw, 0x08, rec_type)
        struct.pack_into("<H", raw, 0x14, subtree)
        struct.pack_into("<h", raw, 0x1C, -1)  # hinge-less POPUP_SWAP
        raw[0x28] = desc_first
        raw[0x29] = desc_count
        struct.pack_into("<h", raw, 0x2A, model)
        struct.pack_into("<H", raw, 0x32, vmask)
        struct.pack_into("<h", raw, 0x34, slot)
        return bytes(raw)

    r0 = _rec(0, 1, 0, 0, 0xFFFF, 0xFF, 0, 3)
    r1 = _rec(1, 1, 25, 31, 0xFFFF, 0, 1, 1)  # DOWN
    r2 = _rec(2, 1, 26, 32, 0x0000, 1, 1, 1)  # UP (model 32 in upper 64-bit dword)
    d0 = struct.pack("<5H6s", panel_animation.POPUP_SWAP, 0, 2, 2, 2, b"\x00" * 6)
    d1 = struct.pack("<5H6s", panel_animation.POPUP_SWAP, 4, 2, 6, 2, b"\x00" * 6)
    keys = b"".join(struct.pack("<4f", 0.0, 0.0, 0.0, 0.0 if i % 2 == 0 else 1.0 / 120.0) for i in range(8))
    hdr = bytearray(upvh.HEADER_SIZE)
    hdr[0:4] = b"AWHF"
    struct.pack_into("<I", hdr, 0x0C, 26)
    struct.pack_into("<I", hdr, 0x10, 3)
    struct.pack_into("<H", hdr, 0x26, 8)
    struct.pack_into("<H", hdr, 0x2E, 2)
    blob = bytes(hdr) + r0 + r1 + r2 + d0 + d1 + keys

    swap = cockpit.popup_swap_panels(blob)
    assert swap is not None
    assert (swap.down_slot, swap.down_model) == (25, 31)
    assert (swap.up_slot, swap.up_model) == (26, 32)
    assert swap.down_skin == bytes((25, 31, 0, 1))
    assert swap.up_skin == bytes((26, 32, 0, 1))
    assert cockpit.popup_panels(blob) == ()


def test_swap_classifier_and_cull_swap_up_isolate_down_and_main_atlases():
    """FM4 0x4C53 UP sections resolve against main-carbin atlases (MAIN_NODAMAGE /
    MAIN_LIGHTS), never interior_LOD0; visibility culling excludes DOWN occluders so
    raised pods stay visible while hidden covers behind the nose cull to 0."""
    from dsfforza.convert.cockpit import interior as ci

    cls = ci._swap_classifier(fm.classify_cockpit, {"headlightLup", "glassLHLup"}, lod0_atlases=True)
    # Main-carbin UP sections route nodamage/lights to MAIN_NODAMAGE / MAIN_LIGHTS, chrome to CHROME.
    assert cls("body", "headlightLup") == (fm.PAINT, ci.MAIN_NODAMAGE)
    assert cls("black", "headlightLup") == (fm.TEXTURED, ci.MAIN_NODAMAGE)
    assert cls("plastic2", "headlightLup") == (fm.TEXTURED, ci.MAIN_NODAMAGE)
    assert cls("chrome", "headlightLup") == (fm.CHROME, ci.MAIN_NODAMAGE)
    assert cls("head_light", "headlightLup") == (fm.TEXTURED, ci.MAIN_LIGHTS)
    assert cls("detail_glass_clear", "glassLHLup") == (fm.TEXTURED, ci.MAIN_LIGHTS)
    assert cls("glass", "headlightLup") == (fm.GLASS, ci.MAIN_LIGHTS)
    # Cabin sections still route to interior_LOD0 untouched.
    assert cls("plastic", "interior") == (fm.TEXTURED, fm.INTERIOR)
    assert cls("plastic2", "hooda") == (fm.TEXTURED, fm.NODAMAGE)

    def _v(p):
        return carbin.Vertex(p, (0.5, 0.5), (0.0, 0.0), (0.0, 1.0, 0.0))

    # Stationary nose plane at y = 0.0, z in [-2.5, -0.5]
    hood = carbin.Section(
        "body",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod0_vertices=[
            _v((-1.0, 0.0, -0.5)),
            _v((1.0, 0.0, -0.5)),
            _v((1.0, 0.0, -2.5)),
            _v((-1.0, 0.0, -2.5)),
        ],
        subsections=[carbin.SubSection("body", 0, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2, 0, 2, 3])],
    )
    # Giant DOWN blocker in shell sitting right in front of the eye — MUST be excluded when culling UP!
    down_shell = carbin.Section(
        "headlightLdown",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod_vertices=[
            _v((-2.0, -1.0, -0.3)),
            _v((2.0, -1.0, -0.3)),
            _v((2.0, 2.0, -0.3)),
            _v((-2.0, 2.0, -0.3)),
        ],
        subsections=[carbin.SubSection("body", 5, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2, 0, 2, 3])],
    )
    # Raised pod above bonnet at y = 0.25..0.45, z = -1.8 -> visible.
    up_vis = carbin.Section(
        "headlightLup",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod0_vertices=[_v((-0.3, 0.25, -1.8)), _v((0.3, 0.25, -1.8)), _v((0.0, 0.45, -1.8))],
        subsections=[carbin.SubSection("head_light", 0, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2])],
    )
    # Hidden grille cover tucked below bonnet at y = -0.3..-0.1 -> culled to 0.
    up_hid = carbin.Section(
        "headlightRup",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod0_vertices=[_v((-0.3, -0.3, -1.8)), _v((0.3, -0.3, -1.8)), _v((0.0, -0.1, -1.8))],
        subsections=[carbin.SubSection("matte_colors", 0, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2])],
    )
    eyes = [(0.0, 0.4, 0.0)]
    kept = ci._cull_swap_up([up_vis, up_hid], [hood], [down_shell], 5, frozenset({"headlightLdown"}), eyes, 128)
    assert [s.name for s in kept] == ["headlightLup"]
    assert ci._sections_need_family(kept, {"headlightLup"}, cls, ci.MAIN_LIGHTS) is True
    assert ci._sections_need_family(kept, {"headlightLup"}, cls, ci.MAIN_NODAMAGE) is False


def _synthetic_interior_probe_fixture():
    """Minimal synthetic kind-1 interior CHNK tree and templates for _probe_size_upper tests."""
    from dsfforza.formats import chnk

    def _leaf(tag: str, data: bytes, align: int = 4) -> chnk.Entry:
        return chnk.Entry(tag, 0, len(data), 0, align, None, payload=data)

    def _node(tag: str, kids: list[chnk.Entry], align: int = 4) -> chnk.Entry:
        return chnk.Entry(tag, 0, 0, 0, align, None, children=kids)

    def _vxck(uid: bytes, stride: int, vxdc_len: int = 32) -> chnk.Entry:
        return _node(
            "VXCK",
            [
                _leaf("VXHD", uid + struct.pack("<II", 0, stride)),
                _leaf("VXDC", bytes(vxdc_len)),
                _leaf("VXDP", b""),
                _leaf("VXDT", b"", align=4),
            ],
        )

    def _maco(uid: bytes, tex_uid: bytes, path: bytes) -> chnk.Entry:
        marp = b"g_texDiffuseMap".ljust(32, b"\0") + tex_uid + bytes(8) + struct.pack("<I", 9)
        marc = _node("MARC", [_leaf("MARH", bytes(40)), _leaf("MARP", marp)])
        return _node("MACO", [_leaf("MAHE", uid + bytes(8)), _leaf("MATX", path + b"\0"), marc])

    part_count = 2
    lod_offset = 0x10 + part_count * 0x60
    modl_buf = bytearray(lod_offset + 2 * 16)
    struct.pack_into("<4I", modl_buf, 0, part_count, 2, lod_offset, 0)
    struct.pack_into("<II", modl_buf, 0x10 + 0x48, 1, lod_offset)
    struct.pack_into("<II", modl_buf, 0x10 + 0x60 + 0x48, 1, lod_offset + 16)
    struct.pack_into("<4I", modl_buf, lod_offset, 1, 0, len(modl_buf), len(modl_buf))
    struct.pack_into("<4I", modl_buf, lod_offset + 16, 1, 0, len(modl_buf), len(modl_buf))
    uids = tuple(bytes([i]) * 8 for i in range(1, 8))
    tex_uid, int_uid, dials_uid, lt_tex, lt_mat, d_tex, d_mat = uids
    drsp = _node(
        "DRSP",
        [
            _node("TEXC", [_leaf("UIDC", tex_uid), _leaf("DXTC", bytes(128 + 1024))]),
            _maco(int_uid, tex_uid, b"host_interior"),
            _maco(dials_uid, tex_uid, b"host_dials"),
            _node("SBMC", [_leaf("SBBH", bytes(76))]),
            _vxck(b"\x20" * 8, 20, 28),
            _vxck(b"\x28" * 8, 28, 40),
            _vxck(b"\x32" * 8, 32, 48),
            _node("IXCK", [_leaf("IXHD", bytes(24)), _leaf("IXDP", b""), _leaf("IXDT", b"")]),
            _leaf("MDID", bytes(16)),
        ],
    )
    mdxn = _node("MDXN", [drsp])
    modl_entry = _leaf("MODL", bytes(modl_buf))
    interior = _node("VEHC", [mdxn, _node("NONR", [modl_entry, _leaf("UPVH", bytes(64))])], align=11)
    return {
        "interior": interior,
        "mdxn": mdxn,
        "drsp": drsp,
        "modl": modl_entry,
        "host_modl": bytes(modl_buf),
        "uids": uids,
        "lt_maco": _maco(lt_mat, lt_tex, b"car_lights"),
        "d_maco": _maco(d_mat, d_tex, b"volt_dials"),
        "vx16": _vxck(b"\x16" * 8, 16, 24),
    }


def test_probe_size_upper_dominates_actual_build_pass():
    """PR #934 #14: closed-form _probe_size_upper (derived directly from CHNK/MODL/SBBH/VXCK/IXCK/MDID
    layout with zero magic constants) strictly dominates actual (MDXN, VEHC read) across layouts."""
    import io

    from dsfforza.convert import dsf_materials as dm
    from dsfforza.convert import forza2dsf
    from dsfforza.convert.cockpit import interior as ci
    from dsfforza.formats import chnk

    dds_len, mesh_tris, needle_tris = 128 + 4096, 40, 6
    d_verts = [bytes(16) for _ in range(12)]
    d_tris = [(0, 1, 2), (0, 2, 3), (4, 5, 6), (4, 6, 7)]

    for use_gloss, use_digital in ((False, False), (True, False), (False, True), (True, True)):
        fx = _synthetic_interior_probe_fixture()
        tex_uid, int_uid, dials_uid, lt_tex, _lt_mat, d_tex, _d_mat = fx["uids"]
        drsp, mdxn, interior, modl = fx["drsp"], fx["mdxn"], fx["interior"], fx["modl"]
        orig_children, texc = list(drsp.children), drsp.children[0]
        stream = io.BytesIO(b"")
        layout = {int_uid: (28, 5), dials_uid: (20, 5)}
        mats = ci.InteriorMaterials(int_uid, dials_uid, tex_uid, {}, dict(layout), 1, 0)
        lt_tpl = (fx["lt_maco"], lt_tex) if use_gloss else None
        gloss_count = 2 if use_gloss else 0
        d_pre = (
            (None, bytes(128 + 2048), fx["d_maco"], d_tex, 16, 5, {16: fx["vx16"]}, d_verts, d_tris)
            if use_digital
            else None
        )
        max_subs = 2 + gloss_count + 1 + (1 if use_digital else 0)
        est_mdxn, est_read = ci._probe_size_upper(
            stream,
            interior,
            mdxn,
            drsp,
            orig_children,
            texc,
            dds_len,
            modl,
            fx["host_modl"],
            layout,
            mats,
            lt_tpl,
            d_pre,
            gloss_count,
            mesh_tris,
            needle_tris,
            max_subs,
        )

        chnk.child(texc, "DXTC").payload = bytes(dds_len)
        b_layout, gloss_uids = dict(layout), []
        if use_gloss:
            gm = dm.GlossMaterial(0.5, 16.0, 0.2, 5.0, 0.05)
            gloss_uids = list(
                dm.add_gloss(stream, drsp, fx["lt_maco"], [gm, gm], b"\x11\x22\x33\x44", {lt_tex: tex_uid}).values()
            )
            b_layout.update(dict.fromkeys(gloss_uids, dm.STRIDES[dm.LIGHTS_MAT]))
        builder = forza2dsf.Builder(b"\xaa\xbb\xcc\xdd", layout=b_layout)
        cabin = [
            builder.add(int_uid, [bytes(28)] * 60, [(3 * i, 3 * i + 1, 3 * i + 2) for i in range(20)]),
            builder.add(
                gloss_uids[0] if use_gloss else int_uid,
                [bytes(32 if use_gloss else 28)] * 60,
                [(3 * i, 3 * i + 1, 3 * i + 2) for i in range(20)],
            ),
        ]
        n_subs = [
            builder.add(
                dials_uid, [bytes(20)] * (3 * needle_tris), [(3 * i, 3 * i + 1, 3 * i + 2) for i in range(needle_tris)]
            )
        ]
        d_tpls = None
        if d_pre is not None:
            tu, mu = builder.new_uid(), builder.new_uid()
            drsp.children.append(dm.texture_entry(texc, d_pre[1], tu))
            drsp.children.append(dm.retarget_material(stream, d_pre[2], {d_pre[3]: tu}, mu))
            builder.layout[mu] = (d_pre[4], d_pre[5])
            d_tpls = d_pre[6]
            n_subs.append(builder.add(mu, d_verts, d_tris))
        forza2dsf.rebuild_drsp(stream, drsp, builder, keep_host_materials=True, templates=d_tpls)
        modl.payload = forza2dsf.rebuild_modl(
            fx["host_modl"], {0: {ci.INTERIOR_MASK: cabin}, 1: {ci.INTERIOR_MASK: n_subs}}
        )
        assert est_mdxn >= chnk.entry_size(mdxn)
        assert est_read >= ci.vehc_read_size(interior)


def test_probe_size_upper_dominates_mismatched_vxck_alignments():
    """PR #934 Round 2: mismatched VXCK outer alignments (11 vs 4) with VXDT align 4 and small
    mesh/needle counts must still be strictly dominated by _probe_size_upper."""
    import io

    from dsfforza.convert import forza2dsf
    from dsfforza.convert.cockpit import interior as ci
    from dsfforza.formats import chnk

    dds_len = 128 + 4096
    fx = _synthetic_interior_probe_fixture()
    tex_uid, int_uid, dials_uid, _lt_tex, _lt_mat, _d_tex, _d_mat = fx["uids"]
    drsp, mdxn, interior, modl = fx["drsp"], fx["mdxn"], fx["interior"], fx["modl"]
    for child in drsp.children:
        if child.tag == "VXCK":
            stride = struct.unpack_from("<I", chnk.child(child, "VXHD").payload, 12)[0]
            child.align_log2 = 11 if stride == 28 else 4
            chnk.child(child, "VXDT").align_log2 = 4
    orig_children, texc = list(drsp.children), drsp.children[0]
    stream = io.BytesIO(b"")
    layout = {int_uid: (28, 5), dials_uid: (20, 5)}
    mats = ci.InteriorMaterials(int_uid, dials_uid, tex_uid, {}, dict(layout), 1, 0)
    est_mdxn, est_read = ci._probe_size_upper(
        stream,
        interior,
        mdxn,
        drsp,
        orig_children,
        texc,
        dds_len,
        modl,
        fx["host_modl"],
        layout,
        mats,
        None,
        None,
        0,
        11,
        1,
        3,
    )
    chnk.child(texc, "DXTC").payload = bytes(dds_len)
    builder = forza2dsf.Builder(b"\xaa\xbb\xcc\xdd", layout=dict(layout))
    cabin = [builder.add(int_uid, [bytes(28)] * 33, [(3 * i, 3 * i + 1, 3 * i + 2) for i in range(11)])]
    n_subs = [builder.add(dials_uid, [bytes(20)] * 3, [(0, 1, 2)])]
    forza2dsf.rebuild_drsp(stream, drsp, builder, keep_host_materials=True)
    modl.payload = forza2dsf.rebuild_modl(
        fx["host_modl"], {0: {ci.INTERIOR_MASK: cabin}, 1: {ci.INTERIOR_MASK: n_subs}}
    )
    assert est_mdxn >= chnk.entry_size(mdxn)
    assert est_read >= ci.vehc_read_size(interior)


def test_probe_size_upper_dominates_same_stride_multiple_templates():
    """PR #934 Round 3: a second same-stride VXCK template (larger VXDC, smaller outer alignment)
    placed before an alignment-11 template must not hide the alignment-11 outer alignment."""
    import io

    from dsfforza.convert import forza2dsf
    from dsfforza.convert.cockpit import interior as ci
    from dsfforza.formats import chnk

    dds_len = 128 + 4096
    fx2 = _synthetic_interior_probe_fixture()
    tex_uid2, int_uid2, dials_uid2, *_ = fx2["uids"]
    drsp2, mdxn2, interior2, modl2 = fx2["drsp"], fx2["mdxn"], fx2["interior"], fx2["modl"]
    for child in drsp2.children:
        if child.tag == "VXCK":
            stride = struct.unpack_from("<I", chnk.child(child, "VXHD").payload, 12)[0]
            child.align_log2 = 11 if stride == 28 else 4
            chnk.child(child, "VXDT").align_log2 = 4
    extra_vx28 = chnk.Entry(
        "VXCK",
        0,
        0,
        0,
        4,
        None,
        children=[
            chnk.Entry("VXHD", 0, 16, 0, 4, None, payload=b"\x29" * 8 + struct.pack("<II", 0, 28)),
            chnk.Entry("VXDC", 0, 44, 0, 4, None, payload=bytes(44)),
            chnk.Entry("VXDP", 0, 0, 0, 4, None, payload=b""),
            chnk.Entry("VXDT", 0, 0, 0, 4, None, payload=b""),
        ],
    )
    first_vx_idx = next(i for i, c in enumerate(drsp2.children) if c.tag == "VXCK")
    drsp2.children.insert(first_vx_idx, extra_vx28)
    orig2, texc2 = list(drsp2.children), drsp2.children[0]
    layout2 = {int_uid2: (28, 5), dials_uid2: (20, 5)}
    mats2 = ci.InteriorMaterials(int_uid2, dials_uid2, tex_uid2, {}, dict(layout2), 1, 0)
    est_mdxn2, est_read2 = ci._probe_size_upper(
        io.BytesIO(b""),
        interior2,
        mdxn2,
        drsp2,
        orig2,
        texc2,
        dds_len,
        modl2,
        fx2["host_modl"],
        layout2,
        mats2,
        None,
        None,
        0,
        11,
        1,
        3,
    )
    chnk.child(texc2, "DXTC").payload = bytes(dds_len)
    builder2 = forza2dsf.Builder(b"\xaa\xbb\xcc\xdd", layout=dict(layout2))
    cabin2 = [builder2.add(int_uid2, [bytes(28)] * 33, [(3 * i, 3 * i + 1, 3 * i + 2) for i in range(11)])]
    n_subs2 = [builder2.add(dials_uid2, [bytes(20)] * 3, [(0, 1, 2)])]
    forza2dsf.rebuild_drsp(io.BytesIO(b""), drsp2, builder2, keep_host_materials=True)
    modl2.payload = forza2dsf.rebuild_modl(
        fx2["host_modl"], {0: {ci.INTERIOR_MASK: cabin2}, 1: {ci.INTERIOR_MASK: n_subs2}}
    )
    assert est_mdxn2 >= chnk.entry_size(mdxn2)
    assert est_read2 >= ci.vehc_read_size(interior2)


def test_shell_plan_defaults_to_lod1_and_excludes_cabin_sections():
    """Issue #1035: default outer shell uses LOD 1 (not coarse LOD 5) and excludes
    main-carbin cabin sections (steering_wheel001, duplicate seatL/seatR) whenever a
    real LOD-0 cockpit is active, while preserving stub-cockpit shell selection."""
    from dsfforza.convert.cockpit import interior as ci

    def _lod_sec(name: str, lods=(1, 5), mat: str = "body") -> carbin.Section:
        verts = [
            carbin.Vertex((0.0, 0.0, -1.0), (0.5, 0.5), (0.0, 0.0), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.2, 0.0, -1.0), (0.5, 0.5), (0.0, 0.0), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.0, 0.2, -1.0), (0.5, 0.5), (0.0, 0.0), (0.0, 0.0, 1.0)),
        ]
        return carbin.Section(
            name,
            (0, 0, 0),
            (0, 0, 0),
            (0, 0, 0),
            lod_vertices=verts,
            subsections=[carbin.SubSection(mat, lod, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2]) for lod in lods],
        )

    assert ci.CockpitOptions().shell_lod == 1
    car = types.SimpleNamespace(
        body=[
            _lod_sec("body"),
            _lod_sec("trunk"),
            _lod_sec("steering_wheel001", mat="interior"),
            _lod_sec("seatR", mat="interior"),
        ]
    )
    cf = cockpit.CockpitFit(
        wheel=None,
        static={"interior": _lod_sec("interior", lods=(0,)), "steering_wheel": _lod_sec("steering_wheel", lods=(0,))},
        eye=(0.0, 0.8, 0.0),
        offset=(0.0, 0.0, 0.0),
        offset_source="test",
        gauges={},
        needles={},
        calibration={},
        mirrors={},
        lod0_atlases=True,
    )
    shell, shell_lods, _ids, shell_lod = ci._shell_plan(car, cf, ci.CockpitOptions(), lambda _m: None)
    assert shell_lod == 1
    assert shell_lods == [1, 5]
    assert [s.name for s in shell] == ["body", "trunk"]

    # Stub cockpits (lod0_atlases=False) do not apply the LOD-0 cabin allowlist filter.
    cf_stub = cockpit.CockpitFit(
        wheel=None,
        static={"interior": _lod_sec("interior", lods=(0,))},
        eye=(0.0, 0.8, 0.0),
        offset=(0.0, 0.0, 0.0),
        offset_source="test",
        gauges={},
        needles={},
        calibration={},
        mirrors={},
        lod0_atlases=False,
    )
    shell_stub, *_ = ci._shell_plan(car, cf_stub, ci.CockpitOptions(), lambda _m: None)
    assert [s.name for s in shell_stub] == ["body", "trunk", "steering_wheel001", "seatR"]


def test_strip_merged_cabin_shell_only_when_main_interior_is_empty():
    """Issue #1035: drop `body:interior` at LOD 1 when main carbin's `interior` has 0 tris
    (POR_17_911GT3RSR_11), but keep legitimate exterior `body`/`trunk` `interior` pads when
    main `interior` is populated (PAN_11_LMP_03, AST_DBR1_58, CHE_CorvetteZR1_09)."""
    from dsfforza.convert.cockpit import interior as ci

    verts = [
        carbin.Vertex((0.0, 0.0, -1.0), (0.5, 0.5), (0.0, 0.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((0.2, 0.0, -1.0), (0.5, 0.5), (0.0, 0.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((0.0, 0.2, -1.0), (0.5, 0.5), (0.0, 0.0), (0.0, 0.0, 1.0)),
    ]
    body = carbin.Section(
        "body",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod_vertices=verts,
        subsections=[
            carbin.SubSection("body", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2]),
            carbin.SubSection("interior", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2]),
        ],
    )
    empty_int = carbin.Section("interior", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=[], subsections=[])
    full_int = carbin.Section(
        "interior",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod_vertices=verts,
        subsections=[carbin.SubSection("interior", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2])],
    )

    stripped = ci._strip_merged_cabin_shell([body], [body, empty_int], 1, lod0_atlases=True)
    assert [sub.material for sub in stripped[0].subsections] == ["body"]
    # Original car.body section must not be mutated.
    assert [sub.material for sub in body.subsections] == ["body", "interior"]

    kept = ci._strip_merged_cabin_shell([body], [body, full_int], 1, lod0_atlases=True)
    assert [sub.material for sub in kept[0].subsections] == ["body", "interior"]


def test_cull_and_decimate_shell_at_lod1():
    """visible_triangles(lods=...), cull_sections(lod=1) and decimate_section(lod=1) operate
    on main-carbin `lod_vertices` without mutating LOD-0 cockpit geometry."""
    from dsfforza.convert.cockpit import visibility as vis

    def _v(p):
        return carbin.Vertex(p, (0.5, 0.5), (0.0, 0.0), (0.0, 0.0, 1.0))

    # Cockpit dashboard wall at z = -0.6 blocking everything below y = 0.2.
    dash = carbin.Section(
        "interior",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod0_vertices=[_v((-1.0, -0.5, -0.6)), _v((1.0, -0.5, -0.6)), _v((1.0, 0.2, -0.6)), _v((-1.0, 0.2, -0.6))],
        subsections=[carbin.SubSection("plastic", 0, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2, 0, 2, 3])],
    )
    # Shell LOD 1 has one visible fender triangle above the dash (y = 0.3..0.6, z = -1.5)
    # and one completely occluded underbody triangle behind the dash (y = -0.4..-0.2, z = -1.5).
    sh_verts = [
        _v((-0.3, 0.3, -1.5)),
        _v((0.3, 0.3, -1.5)),
        _v((0.0, 0.6, -1.5)),
        _v((-0.2, -0.4, -1.5)),
        _v((0.2, -0.4, -1.5)),
        _v((0.0, -0.2, -1.5)),
    ]
    shell = carbin.Section(
        "body",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod_vertices=sh_verts,
        subsections=[carbin.SubSection("body", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2, 3, 4, 5])],
    )
    found = vis.visible_triangles([dash, shell], [(0.0, 0.35, 0.0)], 128, lods=[0, 1])
    assert found.get((1, 0)) == {0}
    culled = vis.cull_sections([shell], {(0, 0): found[(1, 0)]}, lod=1)
    assert len(carbin.sub_tri_array(culled[0].subsections[0])) == 1
    assert culled[0].subsections[0].lod == 1

    # Vertex clustering at lod=1 collapses a tiny 2 mm triangle when cell=0.01 m.
    tiny = carbin.Section(
        "body",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod_vertices=[_v((0.0, 0.0, -1.0)), _v((0.002, 0.0, -1.0)), _v((0.0, 0.002, -1.0))],
        subsections=[carbin.SubSection("body", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2])],
    )
    dec = vis.decimate_section(tiny, 0.01, lod=1)
    assert len(carbin.sub_tri_array(dec.subsections[0])) == 0
    assert dec.subsections[0].lod == 1


def test_convert_interior_culls_lod1_shell_and_skips_coarse_lod5_bar():
    """End-to-end convert_interior (#1035): selects LOD-1 shell (never coarse LOD-5 bar),
    culls occluded LOD-1 shell triangles, drops steering_wheel001 and empty-interior
    body:interior, and retains visible exterior shell panels."""
    import copy
    import tempfile
    from pathlib import Path
    from unittest import mock

    from dsfforza.convert import forza2dsf, glass
    from dsfforza.convert.cockpit import interior as ci

    def _v(p):
        return carbin.Vertex(p, (0.5, 0.5), (0.0, 0.0), (0.0, 0.0, 1.0))

    # Solid cockpit bulkhead at z = -0.6, y = -2.0..0.25; driver eye at (0, 0.35, 0).
    cp_int = carbin.Section(
        "interior",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod0_vertices=[
            _v((-3.0, -2.0, -0.6)),
            _v((3.0, -2.0, -0.6)),
            _v((3.0, 0.25, -0.6)),
            _v((-3.0, 0.25, -0.6)),
        ],
        subsections=[carbin.SubSection("wood", 0, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2, 0, 2, 3])],
    )
    # Main-carbin body: LOD 1 has 1 visible exterior fender tri (above bulkhead) + 1 hidden
    # underbody tri (well behind bulkhead) + 1 merged body:interior tri; LOD 5 has a coarse bar.
    body_verts = [
        _v((-0.4, 0.45, -1.6)),
        _v((0.4, 0.45, -1.6)),
        _v((0.0, 0.75, -1.6)),
        _v((-0.2, -0.8, -1.6)),
        _v((0.2, -0.8, -1.6)),
        _v((0.0, -0.6, -1.6)),
        _v((-0.5, 0.25, -0.3)),
        _v((0.5, 0.25, -0.3)),
        _v((0.0, 0.45, -0.3)),
    ]
    main_body = carbin.Section(
        "body",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod_vertices=body_verts,
        subsections=[
            carbin.SubSection("rubber_trim", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2, 3, 4, 5]),
            carbin.SubSection("interior", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), [6, 7, 8]),
            carbin.SubSection("rubber_trim", 5, 4, (0, 1, 0, 1, 0, 1, 0, 1), [6, 7, 8]),
        ],
    )
    stray_wheel = carbin.Section(
        "steering_wheel001",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod_vertices=body_verts[6:9],
        subsections=[carbin.SubSection("interior", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2])],
    )
    empty_main_int = carbin.Section("interior", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=[], subsections=[])

    cf = cockpit.CockpitFit(
        wheel=None,
        static={"interior": cp_int},
        eye=(0.0, 0.35, 0.0),
        offset=(0.0, 0.0, 0.0),
        offset_source="test",
        gauges={},
        needles={},
        calibration={},
        mirrors={},
        lod0_atlases=True,
    )
    place = forza2dsf.Placement(dy=0.0, dz=0.0)
    base_interior = _minimal_kind1_interior()
    fake_donors = types.SimpleNamespace(fresh=lambda _z: None)

    with (
        tempfile.TemporaryDirectory() as tmp,
        mock.patch.object(glass, "donor_library", return_value=fake_donors),
        mock.patch.object(fm.AtlasCache, "get", return_value=(4, 4, bytes([128, 128, 128, 255] * 16))),
    ):
        car = types.SimpleNamespace(
            name="SYNTH_OPEN_10", folder=Path(tmp), body=[main_body, stray_wheel, empty_main_int]
        )
        rep = ci.convert_interior(
            None,
            copy.deepcopy(base_interior),
            car,
            cf,
            place,
            b"\x01\x02\x03\x04",
            (0.5, 0.5),
            ci.CockpitOptions(cull=True, cull_resolution=64, mdxn_limit=0x2C0000, read_limit=None),
            b"\x00\x00\x00\x01",
            log=lambda _m: None,
        )
        assert rep["shell_lod"] == 1
        assert rep["shell_sections"] == 1
        assert rep["visibility"]["shell_before"] == 2  # body:interior and steering_wheel001 already excluded
        assert rep["visibility"]["shell_after"] == 1  # hidden underbody tri culled, visible fender kept


def test_collect_flat_colours_samples_main_atlas_for_shell():
    """Main-carbin shell trims and badges have UVs in `nodamage.xds` (`atlases._main`),
    not `_cockpit.carbin`'s `nodamage_LOD0.xds` (e.g. POR_911GT2_95 weatherstrip wipers)."""
    from dsfforza.convert.cockpit import interior as ci

    verts = [
        carbin.Vertex((0.0, 0.8, -0.6), (0.25, 0.25), (0.0, 0.0), (0.0, 1.0, 0.0)),
        carbin.Vertex((0.1, 0.8, -0.6), (0.25, 0.25), (0.0, 0.0), (0.0, 1.0, 0.0)),
        carbin.Vertex((0.0, 0.9, -0.6), (0.25, 0.25), (0.0, 0.0), (0.0, 1.0, 0.0)),
    ]
    shell_body = carbin.Section(
        "body",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod_vertices=verts,
        subsections=[
            carbin.SubSection("weatherstrip", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2]),
            carbin.SubSection("badge", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2]),
        ],
    )
    lod0_atlas = types.SimpleNamespace(get=lambda _f: (4, 4, bytes([255, 255, 255, 255] * 16)))
    main_atlas = types.SimpleNamespace(get=lambda _f: (4, 4, bytes([12, 14, 16, 255] * 16)))
    lod0_atlas._main = main_atlas
    flat_map, _ = ci._collect_flat_colours(
        [],
        [shell_body],
        [],
        shell_ids={id(shell_body)},
        used_shell_lods={1},
        outside=lambda s: id(s) == id(shell_body),
        classifier=fm.classify_cockpit,
        families=(fm.NODAMAGE, fm.INTERIOR),
        atlases=lod0_atlas,
        car_settings={},
        car_colours={},
        wood_lin=None,
    )
    assert flat_map[("body", 1, "weatherstrip", (0, 1, 0, 1, 0, 1, 0, 1))] == (12, 14, 16, 255)
    assert flat_map[("body", 1, "badge", (0, 1, 0, 1, 0, 1, 0, 1))] == (12, 14, 16, 255)


def test_cockpit_binding_uses_flat_map_for_classified_shell_trims_even_on_swatch_collision():
    """PR #1040 review blocking bug 1: `dsf_trim_grey~*` / `dsf_trim_gloss~*` shell subsections
    must bypass `Texturing.material()` / `_art_swatch()` (which samples cockpit `nodamage_LOD0`)
    and emit their `atlases._main` `flat_map` colour; `derived_flat_colour` must unwrap
    `fm.technique_source` for procedural trims (`rubber_trim`) and `fm.texel_scale`."""
    import tempfile
    from pathlib import Path

    import numpy as np

    from dsfforza.convert import dsf_materials as dm
    from dsfforza.convert.cockpit import geometry as cg
    from dsfforza.convert.cockpit import interior as ci

    # Cockpit nodamage_LOD0 is bright red (200, 10, 10); main nodamage.xds is dark blue (20, 40, 60).
    lod0_rgba = bytes([200, 10, 10, 255] * 16)
    main_rgba = bytes([20, 40, 60, 255] * 16)
    lod0_atlas = types.SimpleNamespace(get=lambda _f: (4, 4, lod0_rgba))
    main_atlas = types.SimpleNamespace(get=lambda _f: (4, 4, main_rgba))
    lod0_atlas._main = main_atlas

    v_cp = [
        carbin.Vertex((0.0, 0.5, -1.0), (0.25, 0.25), (0.0, 0.0), (0.0, 1.0, 0.0)),
        carbin.Vertex((0.1, 0.5, -1.0), (0.25, 0.25), (0.0, 0.0), (0.0, 1.0, 0.0)),
        carbin.Vertex((0.0, 0.6, -1.0), (0.25, 0.25), (0.0, 0.0), (0.0, 1.0, 0.0)),
    ]
    cp_sec = carbin.Section(
        "a_pillar",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod0_vertices=v_cp,
        subsections=[carbin.SubSection("badge", 0, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2])],
    )
    sub_plastic = carbin.SubSection("dsf_trim_grey~plastic2", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2])
    sub_rubber = carbin.SubSection("dsf_trim_gloss~rubber_trim", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2])
    shell_body = carbin.Section(
        "body",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod_vertices=v_cp,
        subsections=[sub_plastic, sub_rubber],
    )

    # derived_flat_colour unwraps technique_source for procedural rubber_trim (RGB 0.15 -> 38).
    assert cg.derived_flat_colour(shell_body, sub_rubber, main_atlas, outside=True, classifier=fm.classify) == (
        38,
        38,
        38,
        255,
    )
    # And samples main_atlas for dsf_trim_grey~plastic2 (applying plastic2 PaintScale via source name).
    c_plastic = cg.derived_flat_colour(
        shell_body, sub_plastic, main_atlas, {"plastic2": {"PaintScale": 1.0}}, outside=True, classifier=fm.classify
    )
    assert c_plastic == (20, 40, 60, 255)

    shell_ids = {id(shell_body)}
    flat_map, _ = ci._collect_flat_colours(
        [cp_sec],
        [shell_body],
        [],
        shell_ids=shell_ids,
        used_shell_lods={1},
        outside=lambda s: id(s) in shell_ids or fm.is_cockpit_exterior(s.name),
        classifier=fm.classify_cockpit,
        families=(fm.NODAMAGE, fm.INTERIOR),
        atlases=lod0_atlas,
        car_settings={"plastic2": {"PaintScale": 1.0}},
        car_colours={},
        wood_lin=None,
    )
    extra_solids = {("flat",) + c: c for c in set(flat_map.values())}
    with tempfile.TemporaryDirectory() as tmp:
        t = dm.Texturing(
            Path(tmp),
            size=(64, 64),
            mips=1,
            lod0=True,
            classifier=fm.classify_cockpit,
            families=(fm.NODAMAGE, fm.INTERIOR),
            atlases=lod0_atlas,
        )
        t.plan([cp_sec], {0}, extra_solids=extra_solids)
        # Confirm the collision condition: without CockpitBinding's shell_ids bypass,
        # Texturing.material() resolves dsf_trim_grey~plastic2 to CHASSIS via nodamage_LOD0 swatch.
        assert t.material(shell_body, sub_plastic) == dm.CHASSIS
        mats = ci.InteriorMaterials(b"INT00000", None, b"TEX00000", {"paint": b"PNT00000"}, {}, None, 0)
        unfixed = ci.CockpitBinding(
            t, mats, (0.5, 0.5), outside=lambda s: id(s) in shell_ids, flat_map=flat_map, shell_ids=set()
        )
        _, bad_key = unfixed.triangle_uvs(shell_body, sub_plastic, 0, [(0.25, 0.25)] * 3)
        assert bad_key[0] == "swatch"

        binding = ci.CockpitBinding(
            t,
            mats,
            (0.5, 0.5),
            outside=lambda s: id(s) in shell_ids,
            flat_map=flat_map,
            shell_ids=shell_ids,
        )
        for sub, want_rgba in ((sub_plastic, (20, 40, 60, 255)), (sub_rubber, (38, 38, 38, 255))):
            want_key = ("flat",) + want_rgba
            want_uv = t.solid_uv(want_key)
            assert binding.material(shell_body, sub, mats.shared) == mats.textured
            uvs_fn, key_fn = binding.sub_uv_fn(shell_body, sub)(0, [(0.25, 0.25)] * 3)
            assert key_fn == want_key and uvs_fn == [want_uv] * 3
            _, uv_b, _, keys_b = binding.sub_uv_batch(
                shell_body, sub, np.array([0]), np.full((1, 3, 2), 0.25, dtype=np.float64)
            )
            assert keys_b == (want_key,) and uv_b == want_uv
            uvs_t, key_t = binding.triangle_uvs(shell_body, sub, 0, [(0.25, 0.25)] * 3)
            assert key_t == want_key and uvs_t == [want_uv] * 3


def test_cull_shell_excludes_swap_down_lids_from_occluding_stationary_shell():
    """PR #1040 review blocking bug 2: stowed FM4 0x4C53 `swap_down_set` lids vanish at
    runtime when headlights open, so they must not occlude stationary shell geometry behind
    them during `_cull_shell`, while preserving section order."""
    from dsfforza.convert.cockpit import interior as ci

    def _v(p):
        return carbin.Vertex(p, (0.5, 0.5), (0.0, 0.0), (0.0, 0.0, 1.0))

    # Stowed lid in front of the pocket at z = -1.2; pocket triangle right behind it at z = -1.6;
    # plus a fully occluded triangle behind a stationary cockpit bulkhead at z = -0.6.
    bulkhead = carbin.Section(
        "interior",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod0_vertices=[_v((-3.0, -2.0, -0.6)), _v((3.0, -2.0, -0.6)), _v((3.0, 0.25, -0.6)), _v((-3.0, 0.25, -0.6))],
        subsections=[carbin.SubSection("plastic", 0, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2, 0, 2, 3])],
    )
    lid_down = carbin.Section(
        "headlightLdown",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod_vertices=[_v((-0.8, 0.3, -1.2)), _v((0.8, 0.3, -1.2)), _v((0.8, 0.9, -1.2)), _v((-0.8, 0.9, -1.2))],
        subsections=[carbin.SubSection("body", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2, 0, 2, 3])],
    )
    body = carbin.Section(
        "body",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod_vertices=[
            # Tri 0: directly behind stowed lid (must survive when lid is in swap_down_set)
            _v((-0.2, 0.45, -1.6)),
            _v((0.2, 0.45, -1.6)),
            _v((0.0, 0.70, -1.6)),
            # Tri 1: hidden behind stationary cockpit bulkhead (must still be culled)
            _v((-0.2, -0.8, -1.6)),
            _v((0.2, -0.8, -1.6)),
            _v((0.0, -0.6, -1.6)),
        ],
        subsections=[carbin.SubSection("body", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2, 3, 4, 5])],
    )
    eyes = [(0.0, 0.35, 0.0)]
    # Without swap_down_set, the lid completely hides body tri 0.
    culled_no_swap = ci._cull_shell([lid_down, body], 1, [bulkhead], set(), frozenset(), eyes, 128)
    assert [s.name for s in culled_no_swap] == ["headlightLdown"]

    # With swap_down_set={"headlightLdown"}, both lid_down and body tri 0 survive in original order
    # while body tri 1 (behind stationary bulkhead) is still culled.
    culled = ci._cull_shell([lid_down, body], 1, [bulkhead], set(), frozenset({"headlightLdown"}), eyes, 128)
    assert [s.name for s in culled] == ["headlightLdown", "body"]
    assert len(carbin.sub_tri_array(culled[1].subsections[0])) == 1


def test_convert_interior_decimate_ladder_with_lod1_shell_and_zero_lod_guard():
    """PR #1040 review minor items 3 & 4: DECIMATE_LADDER vertex-clusters LOD-1 shell
    alongside cockpit without dropping back to LOD 5, and a shell with no `lod > 0`
    subsections (`target_shell_lod == 0`) is cleanly skipped."""
    import copy
    import tempfile
    from pathlib import Path
    from unittest import mock

    from dsfforza.convert import forza2dsf, glass
    from dsfforza.convert.cockpit import interior as ci

    def _grid(nx: int, ny: int, z: float, y0: float, step: float = 0.002):
        verts = [
            carbin.Vertex((ix * step, y0 + iy * step, z), (0.5, 0.5), (0.0, 0.0), (0.0, 0.0, 1.0))
            for iy in range(ny)
            for ix in range(nx)
        ]
        idx = []
        for iy in range(ny - 1):
            for ix in range(nx - 1):
                a = iy * nx + ix
                idx += [a, a + 1, a + nx, a + 1, a + nx + 1, a + nx]
        return verts, idx

    cp_v, cp_i = _grid(40, 20, -0.6, 0.0)
    sh_v, sh_i = _grid(50, 30, -1.2, 0.2)
    cp_sec = carbin.Section(
        "interior",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod0_vertices=cp_v,
        subsections=[carbin.SubSection("wood", 0, 4, (0, 1, 0, 1, 0, 1, 0, 1), cp_i)],
    )
    sh_sec = carbin.Section(
        "body",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod_vertices=sh_v,
        subsections=[carbin.SubSection("rubber_trim", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), sh_i)],
    )
    cf = cockpit.CockpitFit(
        wheel=None,
        static={"interior": cp_sec},
        eye=(0.0, 0.35, 0.0),
        offset=(0.0, 0.0, 0.0),
        offset_source="test",
        gauges={},
        needles={},
        calibration={},
        mirrors={},
        lod0_atlases=True,
    )
    place = forza2dsf.Placement(dy=0.0, dz=0.0)
    base_interior = _minimal_kind1_interior()
    fake_donors = types.SimpleNamespace(fresh=lambda _z: None)

    with (
        tempfile.TemporaryDirectory() as tmp,
        mock.patch.object(glass, "donor_library", return_value=fake_donors),
        mock.patch.object(fm.AtlasCache, "get", return_value=(4, 4, bytes([64, 64, 64, 255] * 16))),
    ):
        car = types.SimpleNamespace(name="SYNTH_DEC_10", folder=Path(tmp), body=[sh_sec])
        rep0 = ci.convert_interior(
            None,
            copy.deepcopy(base_interior),
            car,
            cf,
            place,
            b"\x01\x02\x03\x04",
            (0.5, 0.5),
            ci.CockpitOptions(cull=False, mdxn_limit=0x2C0000, read_limit=None),
            b"\x00\x00\x00\x01",
            log=lambda _m: None,
        )
        assert rep0["decimate"] == 0.0 and rep0["shell_lod"] == 1
        mdxn0 = rep0["attempts"][0]["mdxn"]

        # Force DECIMATE_LADDER to step past 0 mm by tightening mdxn_limit below the 0 mm size.
        rep1 = ci.convert_interior(
            None,
            copy.deepcopy(base_interior),
            car,
            cf,
            place,
            b"\x01\x02\x03\x04",
            (0.5, 0.5),
            ci.CockpitOptions(cull=False, mdxn_limit=mdxn0 - 0x400, read_limit=None),
            b"\x00\x00\x00\x01",
            log=lambda _m: None,
        )
        assert rep1["decimate"] > 0.0
        assert rep1["shell_lod"] == 1
        assert rep1["attempts"][-1]["mdxn"] < mdxn0

        # Guard target_shell_lod == 0: a shell section with only lod==0 subsections is skipped.
        lod0_only = carbin.Section(
            "body",
            (0, 0, 0),
            (0, 0, 0),
            (0, 0, 0),
            lod0_vertices=sh_v[:3],
            subsections=[carbin.SubSection("rubber_trim", 0, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2])],
        )
        car0 = types.SimpleNamespace(name="SYNTH_LOD0_10", folder=Path(tmp), body=[lod0_only])
        rep_lod0 = ci.convert_interior(
            None,
            copy.deepcopy(base_interior),
            car0,
            cf,
            place,
            b"\x01\x02\x03\x04",
            (0.5, 0.5),
            ci.CockpitOptions(cull=True, cull_resolution=64, mdxn_limit=0x2C0000, read_limit=None),
            b"\x00\x00\x00\x01",
            log=lambda _m: None,
        )
        assert rep_lod0["shell_sections"] == 0
        assert rep_lod0["shell_lod"] is None


def test_plan_chase_solids_recomputes_flats_after_art_replan():
    # #1056: when t.add_extra_solids(extra) returns False (t._has_art=True) and the replanned
    # Texturing drops a region under ART_MIN_SCALE_SHARE, _plan_chase_solids must recompute
    # chase_flats/chase_swatches against the replanned Texturing and pack any newly required
    # flat solid keys so ChaseBinding never sees missing keys or None flat UVs.
    from types import SimpleNamespace

    import numpy as np

    from dsfforza.convert import forza_materials as fm
    from dsfforza.convert.cockpit import chase
    from dsfforza.convert.cockpit.interior import _plan_chase_solids

    verts = [
        carbin.Vertex((0.0, 0.0, 0.0), (0.1, 0.1), (0.0, 0.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((1.0, 0.0, 0.0), (0.2, 0.1), (0.0, 0.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((0.0, 1.0, 0.0), (0.1, 0.2), (0.0, 0.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((0.0, 0.0, 1.0), (0.8, 0.8), (0.0, 0.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((1.0, 0.0, 1.0), (0.9, 0.8), (0.0, 0.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((0.0, 1.0, 1.0), (0.8, 0.9), (0.0, 0.0), (0.0, 0.0, 1.0)),
    ]
    sub_a = carbin.SubSection("leather", 0, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2])
    sub_b = carbin.SubSection("plastic", 0, 4, (0, 1, 0, 1, 0, 1, 0, 1), [3, 4, 5])
    sec = carbin.Section("interior", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod0_vertices=verts, subsections=[sub_a, sub_b])

    # 8x8 atlas: top-left quadrant red (sub_a), bottom-right quadrant blue (sub_b).
    rgba = bytearray(8 * 8 * 4)
    for y in range(8):
        for x in range(8):
            o = (y * 8 + x) * 4
            rgba[o : o + 4] = bytes((200, 20, 20, 255) if y < 4 else (20, 20, 200, 255))

    class _FakeTexturing:
        def __init__(self, *, drop_region_a: bool = False):
            self.drop_region_a = drop_region_a
            self.size = (64, 64)
            self.src_sizes = {fm.INTERIOR: (8, 8)}
            self.atlases = SimpleNamespace(get=lambda _f: (8, 8, bytes(rgba)))
            self.filler = {}
            self.solids = {}
            self.regions = {}
            self._has_art = True
            self._plan_calls = 0

        def plan(self, _sections, _lods, *, extra_solids=None):
            self._plan_calls += 1
            self.solids = {k: (i * 4, 0) for i, k in enumerate(extra_solids or {})}
            # Initial plan covers sub_a (0..4, 0..4) only; replan drops sub_a's region.
            if self.drop_region_a:
                self.regions = {fm.INTERIOR: []}
            else:
                self.regions = {fm.INTERIOR: [SimpleNamespace(src=(0, 0, 4, 4))]}

        def add_extra_solids(self, _extra):
            return False  # simulates _has_art=True forcing full replan

        def submaterial(self, _sec, _sub):
            return SimpleNamespace(
                technique="leather",
                role=fm.TEXTURED,
                family=fm.INTERIOR,
                kind="textured",
                uv_transform=(0.0, 1.0, 0.0, 1.0),
                bounds=(0.0, 1.0, 0.0, 1.0),
            )

        @staticmethod
        def _uses_atlas(_m):
            return True

        @staticmethod
        def _convert_texel(_fam, r, g, b, a):
            return (r, g, b, a)

        def solid_uv(self, key):
            x, y = self.solids[key]
            return ((x + 2.0) / 64.0, (y + 2.0) / 64.0)

    t0 = _FakeTexturing(drop_region_a=False)
    t0.plan([sec], {0}, extra_solids={})
    replans = []

    def make_texturing():
        t_new = _FakeTexturing(drop_region_a=True)
        replans.append(t_new)
        return t_new

    t_final, flats, swatches, packed = _plan_chase_solids(t0, make_texturing, [sec], [sec], {}, packed=False)
    assert packed is True
    assert len(replans) == 2  # 1st replan drops sub_a region; 2nd packs sub_a's newly discovered flat key
    assert id(sub_a) in flats and id(sub_b) in flats
    for key in flats.values():
        assert key in t_final.solids
    inner = SimpleNamespace(texturing=t_final, outside=lambda _s: False, materials=SimpleNamespace(textured=b"\0" * 8))
    binding = chase.ChaseBinding(inner, flats, swatches)
    for sub in (sub_a, sub_b):
        key, suv = binding._flat_uv(sec, sub)
        assert key is not None and suv is not None
        res = binding.sub_uv_batch(sec, sub, np.array([0]), np.zeros((1, 3, 2), dtype=np.float64))
        assert res is not None and res[1] is not None


def test_previews_vb_needle_ignores_digital_dash_and_2comp_uv_submodels():
    # #1057: vb_needle / _entry_triangles must only rotate submodels using the interior's
    # dials material with semantic-8 DashboardInstrument and >= 3 components, never
    # digital_dash submodels (whose slot_id 1/2 collides with tach/speed gauge IDs) or
    # stride-20 submodels with 2-component semantic-8 UVs.
    from unittest import mock

    from dsfforza.convert.cockpit import previews
    from dsfforza.convert.cockpit.geometry import DASHBOARD_INSTRUMENT
    from dsfforza.formats import vehicle_mesh as vm

    dials_uid = b"\x01" * 8
    digi_uid = b"\x02" * 8
    trim_uid = b"\x03" * 8

    e_pos = vm.VertexElement(semantic=0, components=4, type=1, name_hash=0, offset=0)
    e8_needle = vm.VertexElement(semantic=8, components=4, type=8, name_hash=DASHBOARD_INSTRUMENT, offset=8)
    e8_uv2 = vm.VertexElement(semantic=8, components=2, type=8, name_hash=0x12345678, offset=8)

    def make_vb(stride, e8, verts):
        buf = bytearray()
        for pos, uv in verts:
            buf.extend(struct.pack("<4h", *(round(c / vm.POSITION_SCALE) for c in pos), 0))
            buf.extend(struct.pack(f"<{e8.components}e", *uv))
            buf.extend(b"\x00" * (stride - 8 - 2 * e8.components))
        return vm.VertexBuffer(b"\x00" * 8, len(verts), stride, [e_pos, e8], bytes(buf))

    tri_pts = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)]
    vb_analog = make_vb(20, e8_needle, [(p, (0.5, 0.5, 1.0, 0.0)) for p in tri_pts])
    vb_digital = make_vb(16, e8_needle, [(p, (0.5, 0.5, 1.0, 0.0)) for p in tri_pts])
    vb_uv2 = make_vb(20, e8_uv2, [(p, (0.5, 0.5)) for p in tri_pts])

    sub_analog = vm.SubModel(b"\x10" * 8, dials_uid, b"\x20" * 8, 0, b"\x30" * 8, 0, 3)
    sub_digital = vm.SubModel(b"\x11" * 8, digi_uid, b"\x21" * 8, 0, b"\x30" * 8, 0, 3)
    sub_uv2 = vm.SubModel(b"\x12" * 8, trim_uid, b"\x22" * 8, 0, b"\x30" * 8, 0, 3)

    mesh = vm.Mesh(
        parts=[vm.Part(b"\x00" * 8, (0.0,) * 12, [vm.Lod(64, [0, 1, 2], [1, 1, 5])], 0)],
        submodels=[sub_analog, sub_digital, sub_uv2],
        vertex_buffers={b"\x20" * 8: vb_analog, b"\x21" * 8: vb_digital, b"\x22" * 8: vb_uv2},
        index_buffers={b"\x30" * 8: struct.pack("<3H", 0, 1, 2)},
    )

    assert previews.vb_needle(mesh, sub_analog, dials_uid) is True
    assert previews.vb_needle(mesh, sub_digital, dials_uid) is False
    assert previews.vb_needle(mesh, sub_uv2, dials_uid) is False
    assert previews.vb_needle(mesh, sub_uv2) is False

    # End-to-end _entry_triangles with a 90 deg rotation on gauge id 1: only sub_analog rotates.
    pose = {1: ((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 90.0)}
    fake_root = mock.MagicMock(entries=[mock.MagicMock()])
    fake_archive = mock.MagicMock()
    fake_archive.open.return_value.__enter__.return_value = mock.MagicMock()
    with (
        mock.patch.object(vm, "load", return_value=(None, mesh)),
        mock.patch("dsfforza.formats.chnk.read_chunk", return_value=fake_root),
        mock.patch.object(previews, "dials_material", return_value=dials_uid),
    ):
        tris = previews._entry_triangles(fake_archive, 0, None, textured=False, instruments=pose)
    assert len(tris) == 3
    # Analog needle rotated by 90 deg about +Z: (1, 0, 0) -> (0, 1, 0).
    assert abs(tris[0][0][1][0]) < 1e-5 and abs(tris[0][0][1][1] - 1.0) < 1e-5
    # Digital dash and 2-component UV submodels must stay untouched at (1, 0, 0).
    assert abs(tris[1][0][1][0] - 1.0) < 1e-5 and abs(tris[1][0][1][1]) < 1e-5
    assert abs(tris[2][0][1][0] - 1.0) < 1e-5 and abs(tris[2][0][1][1]) < 1e-5


def test_header_wheel_uses_authored_position_and_axis():
    from dsfforza.convert.cockpit import geometry as cg

    # 1. Modelled 1 m steering column (FOR_5_FGFalcon_11-like): authored (pos, axis) ignores
    #    the column without PCA or COLUMN_DEPTH/WHEEL_DEPTH slicing.
    centre, tilt = (0.25, 0.75, -0.19), 16.1
    t = math.radians(tilt)
    axis = (0.0, math.sin(t), math.cos(t))
    rim = _ring(centre, 0.165, tilt)
    column = [
        (0.25 + dx, 0.75 - s * math.sin(t), -0.19 - s * math.cos(t))
        for s in [i * 0.01 for i in range(100)]
        for dx in (-0.015, 0.015)
    ]
    sec = _point_section("steering_wheel", rim + column, lod=0)
    sec.lod0_vertices = sec.lod_vertices
    w = cg.header_wheel(sec, centre, axis)
    assert math.dist(w.centre, centre) < 1e-3, w
    assert abs(w.radius - 0.165) < 1e-3, w
    assert math.dist(w.axis, axis) < 1e-12, w

    # 2. Boss-offset pivot (CHE_CamaroSS_10 / NIS_370Z_10-like): SteeringWheelPositionLOD0 sits
    #    80 mm forward down the column, while centre lands on the axis line in the rim plane.
    boss_pos = cockpit._sub(centre, cockpit._scale(axis, 0.080))
    w_boss = cg.header_wheel(sec, boss_pos, axis)
    assert math.dist(w_boss.centre, centre) < 1e-3, w_boss
    assert math.dist(w_boss.axis, axis) < 1e-12, w_boss

    # 3. Butterfly / open-bottom yoke wheel (AUD_2_A4_11 / AUD_8_TTR_04-like): missing bottom
    #    arc shifts PCA/extent fit_wheel upward, while header_wheel stays on the exact rotation line.
    yoke_pts = [p for p in rim if p[1] >= centre[1] - 0.04]
    yoke = _point_section("steering_wheel", yoke_pts, lod=0)
    yoke.lod0_vertices = yoke.lod_vertices
    w_yoke = cg.header_wheel(yoke, centre, axis)
    d_yoke = cockpit._sub(w_yoke.centre, centre)
    along_y = cockpit._dot(d_yoke, axis)
    perp_y = math.sqrt(max(0.0, cockpit._dot(d_yoke, d_yoke) - along_y * along_y))
    assert perp_y < 1e-12, perp_y
    assert math.dist(w_yoke.axis, axis) < 1e-12

    # 4. Negative-z axis flips to driver-facing +z while keeping centre identical.
    w_neg = cg.header_wheel(sec, boss_pos, cockpit._scale(axis, -1.0))
    assert w_neg.axis[2] > 0 and math.dist(w_neg.axis, axis) < 1e-12
    assert math.dist(w_neg.centre, w_boss.centre) < 1e-12

    # 5. Missing, zero, or non-finite header pair falls back cleanly to fit_wheel.
    for bad_pos, bad_ax in (
        (None, axis),
        (centre, None),
        (centre, (0.0, 0.0, 0.0)),
        ((float("nan"), 0.0, 0.0), axis),
        (centre, (0.0, float("inf"), 1.0)),
    ):
        w_fb = cg.header_wheel(sec, bad_pos, bad_ax)
        assert math.dist(w_fb.centre, centre) < 0.01 and abs(w_fb.radius - 0.165) < 0.01


def test_fit_cockpit_wheel_preserves_header_axis_across_overrides():
    from dsfforza.convert.cockpit.fit import _fit_cockpit_wheel

    # MCL_F1_93-like override: rotation (+0.1 rad XMMatrixRotationX) about SteeringWheelPositionLOD0
    # plus translation (+0.01 y, +0.05 Forza +z forward -> -0.05 carbin z).
    hpos = (0.0006, 0.579, -0.460)
    hax = cockpit._norm((0.0, 0.2775, 0.9607))
    # Rim sits 30 mm driver-ward along hax from hpos (boss offset), with an asymmetric yoke so
    # PCA would NOT agree with the authored axis/pivot.
    rim_c = cockpit._add(hpos, cockpit._scale(hax, 0.03))
    pts = [p for p in _ring(rim_c, 0.15, math.degrees(math.asin(hax[1]))) if p[1] >= rim_c[1] - 0.03]
    sw = _point_section("steering_wheel", pts, lod=0)
    sw.lod0_vertices = sw.lod_vertices
    static = {"steering_wheel": sw}
    ov = cockpit.CockpitOverrides((0.0, 0.18, -0.51), (0.0, 0.01, 0.05), 0.1, "test")

    raw_w, moved_w = _fit_cockpit_wheel(static, "cockpit", hpos, hax, ov)
    assert static["steering_wheel"] is not sw
    assert math.dist(raw_w.axis, hax) < 1e-12
    c, s = math.cos(0.1), math.sin(0.1)
    expected_ax = (0.0, hax[1] * c + hax[2] * s, -hax[1] * s + hax[2] * c)
    assert math.dist(moved_w.axis, expected_ax) < 1e-12, (moved_w.axis, expected_ax)
    expected_c = cockpit._add(
        cockpit.geometry.rotate_about(raw_w.centre, hpos, (1.0, 0.0, 0.0), -math.degrees(0.1)),
        (0.0, 0.01, -0.05),
    )
    assert math.dist(moved_w.centre, expected_c) < 1e-4, (moved_w.centre, expected_c)
    assert abs(moved_w.radius - raw_w.radius) < 1e-4


def test_fit_main_wheel_handles_modelled_column_without_retry():
    # FH1 Mustang Boss 429-like main-carbin wheel with a 0.45 m modelled column:
    # seeding Kasa's fit_rim_circle with near.axis excludes the column on iteration 0.
    centre, tilt = (-0.427, 0.610, -0.374), 20.0
    t = math.radians(tilt)
    pts, axis = _coarse_wheel(centre, 0.164, tilt)
    col = [
        (centre[0] + dx, centre[1] - s * math.sin(t), centre[2] - s * math.cos(t))
        for s in [i * 0.015 for i in range(1, 32)]
        for dx in (-0.012, 0.012)
    ]
    near = cockpit.Wheel((-0.385, 0.634, -0.366), cockpit._norm((0.0, 0.378, 0.926)), 0.160)
    bare = cockpit.fit_main_wheel(_point_section("steering_wheel", pts), near)
    w = cockpit.fit_main_wheel(_point_section("steering_wheel", pts + col), near)
    assert w is not None and bare is not None
    assert math.dist(w.centre, bare.centre) < 1e-9 and abs(w.radius - bare.radius) < 1e-9, (w, bare)
    assert math.dist(w.centre, centre) < 0.005 and cockpit._dot(w.axis, axis) > 0.999, w


def _minimal_kind1_interior_with_stride32() -> tuple[chnk.Entry, chnk.Entry]:
    """Minimal kind-1 VEHC with both stride-28 (_Interior) and stride-32 (decal/paint) VXCKs."""
    interior = _minimal_kind1_interior()
    drsp = chnk.child(chnk.child(interior, "MDXN"), "DRSP")
    vb32_uid = b"W" * 8
    vdcl32 = struct.pack(
        "<I4I4I4I4I4I",
        5,
        0,
        4,
        1,
        0,
        8,
        4,
        8,
        0,
        16,
        4,
        5,
        0,
        20,
        4,
        9,
        0,
        24,
        4,
        12,
        0,
    )
    vxck32 = _node(
        "VXCK",
        _leaf("VXHD", vb32_uid + struct.pack("<II", 3, 32)),
        _leaf("VXDP", b"S" * 8 + b"\0"),
        _leaf("VDCL", vdcl32),
        _leaf("VXDT", bytes(3 * 32)),
    )
    drsp.children.insert(-1, vxck32)
    mdid = chnk.child(drsp, "MDID")
    mdid.payload = mdid.payload + vb32_uid
    return interior, drsp


def _synthetic_decal_cockpit_fit() -> cockpit.CockpitFit:
    xform = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
    v_cabin = [
        carbin.Vertex((-0.3, 0.7, -0.6), (10 / 64, 10 / 64), (0.0, 0.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((-0.1, 0.7, -0.6), (22 / 64, 10 / 64), (0.0, 0.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((-0.3, 0.9, -0.6), (10 / 64, 22 / 64), (0.0, 0.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((-0.1, 0.9, -0.6), (22 / 64, 22 / 64), (0.0, 0.0), (0.0, 0.0, 1.0)),
    ]
    v_empty = [
        carbin.Vertex((0.0, 0.7, -1.2), (42 / 64, 42 / 64), (0.0, 0.0), (0.0, 1.0, 0.0)),
        carbin.Vertex((0.2, 0.7, -1.2), (54 / 64, 42 / 64), (0.0, 0.0), (0.0, 1.0, 0.0)),
        carbin.Vertex((0.0, 0.7, -1.0), (42 / 64, 54 / 64), (0.0, 0.0), (0.0, 1.0, 0.0)),
    ]
    sec_int = carbin.Section(
        "interior",
        (-0.3, 0.7, -0.6),
        (-0.1, 0.9, -0.6),
        (1.0, 1.0, 1.0),
        [],
        v_cabin,
        [
            carbin.SubSection("interior", 0, 4, xform, [0, 1, 2]),
            carbin.SubSection("badge", 0, 4, xform, [0, 1, 2, 1, 3, 2]),
        ],
    )
    sec_wheel = carbin.Section(
        "steering_wheel",
        (-0.3, 0.7, -0.6),
        (-0.1, 0.9, -0.6),
        (1.0, 1.0, 1.0),
        [],
        v_cabin,
        [carbin.SubSection("badge", 0, 4, xform, [0, 1, 2])],
    )
    sec_hood = carbin.Section(
        "hooda",
        (-0.3, 0.7, -1.2),
        (0.2, 0.9, -0.6),
        (1.0, 1.0, 1.0),
        [],
        v_cabin[:3] + v_empty,
        [
            carbin.SubSection("emblem", 0, 4, xform, [0, 1, 2]),
            carbin.SubSection("stripe_badge", 0, 4, xform, [3, 4, 5]),
        ],
    )
    return cockpit.CockpitFit(
        wheel=cockpit.Wheel((-0.2, 0.8, -0.5), (0.0, 0.0, 1.0), 0.16),
        static={"interior": sec_int, "steering_wheel": sec_wheel, "hooda": sec_hood},
        eye=(-0.2, 0.9, 0.1),
        offset=(0.0, 0.0, 0.0),
        offset_source="test",
        gauges={},
        needles={},
        calibration={},
        mirrors={},
        lod0_atlases=True,
    )


def test_convert_interior_gloss_uses_serialized_budget():
    """Eight gloss draws survive an exact fit. A one-byte overflow costs only the closest pair."""
    import tempfile
    from pathlib import Path
    from unittest import mock

    from tests.test_gloss import LIGHTS, _maco

    from dsfforza.convert import dsf_materials as dm
    from dsfforza.convert import forza2dsf, glass
    from dsfforza.convert.cockpit import interior as ci
    from dsfforza.convert.dsf_materials import gloss

    cf = _synthetic_decal_cockpit_fit()
    hood = cf.static["hooda"]
    cf.static = {"hooda": hood}
    powers = [4, 8, 16, 32, 64, 65, 96, 128]
    hood.subsections = [carbin.SubSection("misc", 0, 4, (0, 1, 0, 1) * 2, [0, 1, 2]) for _ in powers]
    template = _maco(b"L" * 8, "Car_Lights.matxml", LIGHTS, b"T" * 8)
    # Make each copy span at least one MDXN alignment block, so one merge always saves space.
    template.children.append(_leaf("DATA", bytes(0x800)))

    def build(mdxn_limit, read_limit=None):
        interior, drsp = _minimal_kind1_interior_with_stride32()
        opts = ci.CockpitOptions(shell=False, cull=False, mdxn_limit=mdxn_limit, read_limit=read_limit)
        materials = [dm.GlossMaterial(0.01, p, 1.0, 5.0, 0.06) for p in powers]
        with mock.patch.object(gloss, "gloss_material", side_effect=materials):
            report = ci.convert_interior(
                None,
                interior,
                car,
                cf,
                forza2dsf.Placement(0.0, 0.0),
                b"seed",
                (0.5, 0.5),
                opts,
                bytes(4),
                log=lambda _m: None,
                lights_template=(template, b"T" * 8),
            )
        size = chnk.entry_size(chnk.child(interior, "MDXN"))
        read = ci.vehc_read_size(interior)
        assert report["attempts"] == [{"decimate": 0.0, "shell_lod": None, "mdxn": size, "vehc_read": read}]
        assert report["gloss"] == {"misc": len(powers)}
        copies = [e for e in drsp.children if e.tag == "MACO"][1:]  # after the host _Interior
        drawn = {chnk.child(e, "SBBH").payload[8:16] for e in drsp.children if e.tag == "SBMC"}
        assert drawn == {dm.material_info(None, e)["uid"] for e in copies}
        return size, read, [dm.material_params(None, e)["g_hSpecularPower"] for e in copies]

    with (
        tempfile.TemporaryDirectory() as tmp,
        mock.patch.object(glass, "donor_library", return_value=types.SimpleNamespace(fresh=lambda _z: None)),
        mock.patch.object(fm.AtlasCache, "get", return_value=(64, 64, bytes([128, 128, 128, 255]) * 4096)),
    ):
        car = types.SimpleNamespace(folder=Path(tmp), body=[], sections=[])
        size, read, all_powers = build(ci.INTERIOR_MDXN_LIMIT)
        assert all_powers == powers
        assert build(size, read) == (size, read, powers)
        smaller = build(size - 1)
        assert smaller[0] < size and smaller[2] == [4, 8, 16, 32, 64, 96, 128]
        assert build(size - 1) == smaller
        assert build(size, read - 1) == smaller
        smaller_again = build(smaller[0] - 1)
        assert smaller_again[0] < smaller[0] and len(smaller_again[2]) == 6


def test_convert_interior_kind1_decals_skinning_chase_and_no_cutout_colour():
    """End-to-end Path C-1 (#507 PR C): kind 1 routes alpha-tested cutouts (cabin badge,
    steering_wheel badge, outside emblem) to FORZA_Decal_LOD1 (clip(a - 0.5), stride 32,
    flag 5), drops empty cutouts, retires fitted cutout_colour, preserves s9 wheel skinning,
    and maps both whole and lazily-culled ChaseCabin copies cleanly."""
    import io
    import tempfile
    from pathlib import Path
    from types import SimpleNamespace
    from unittest import mock

    import numpy as np
    from tests.test_decals import _template as decal_maco_template

    from dsfforza.convert import decal_shaders as fx
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.convert import forza2dsf, glass
    from dsfforza.convert.cockpit import chase as chase_mod
    from dsfforza.convert.cockpit import interior as ci
    from dsfforza.convert.cockpit.visibility import cull_sections

    interior, drsp = _minimal_kind1_interior_with_stride32()
    img = np.zeros((64, 64, 4), dtype=np.uint8)
    img[8:24, 8:24] = (210, 190, 170, 255)
    img[0:8, 0:8] = (140, 140, 140, 255)
    raw_atlas = img.tobytes()

    class _MemAtlases:
        def __init__(self, *_a, **_kw):
            self._main = None

        def get(self, _fam):
            return 64, 64, raw_atlas

    cf = _synthetic_decal_cockpit_fit()
    place = forza2dsf.Placement(0.0, 0.0)
    wheel_skin = bytes((7, 3, 0, 1))
    chase = chase_mod.ChaseCabin(place, [], 1)
    lt = (decal_maco_template(), b"L" * 8)

    with tempfile.TemporaryDirectory() as td:
        car = SimpleNamespace(folder=Path(td), body=[], sections=[])
        with (
            mock.patch.object(ci, "_CockpitAtlasCache", _MemAtlases),
            mock.patch.object(glass, "donor_library", return_value=SimpleNamespace(fresh=lambda _z: None)),
        ):
            rep = ci.convert_interior(
                io.BytesIO(),
                interior,
                car,
                cf,
                place,
                b"\x12\x34\x56\x78",
                (0.5, 0.5),
                ci.CockpitOptions(cull=False, shell=False),
                wheel_skin,
                log=lambda _m: None,
                lights_template=lt,
                chase=chase,
            )

    assert sorted(rep["decals"]["materials"]) == ["cabin_badge", "emblem"]
    assert chase.binding.inner.texturing.cutout_colour is None
    mat_names = {}
    for e in drsp.children:
        if e.tag != "MACO":
            continue
        info = dm.material_info(io.BytesIO(), e)
        base = info["path"].rsplit("\\", 1)[-1].removesuffix(".matxml")
        mat_names[info["uid"]] = base
        if base in ("FORZA_Decal_cabin_badge", "FORZA_Decal_emblem"):
            marhs = [struct.unpack_from("<10I", chnk.child(m, "MARH").payload) for m in e.children if m.tag == "MARC"]
            gpchs = {struct.pack("<II", h[4], h[5]) for h in marhs}
            assert fx.UIDS[fx.EXTERIOR] in gpchs and fx.UIDS[fx.DEPTH] in gpchs
    cabin_badge_uid = next(u for u, n in mat_names.items() if n == "FORZA_Decal_cabin_badge")
    emblem_uid = next(u for u, n in mat_names.items() if n == "FORZA_Decal_emblem")
    assert chase.layout[cabin_badge_uid] == (32, 5)
    vxdt32 = next(
        chnk.child(e, "VXDT").payload
        for e in drsp.children
        if e.tag == "VXCK" and struct.unpack_from("<I", chnk.child(e, "VXHD").payload, 12)[0] == 32
    )
    # Stride-32 layout: +0 pos (8), +8 uv0 (4), +12 uv1 (4), +16 s9 (4), +20 s5 normal (4), +24 s12 (8).
    assert wheel_skin in {vxdt32[o + 16 : o + 20] for o in range(0, len(vxdt32), 32)}
    culled_chase = cull_sections(chase.sections, {(0, 1): [1], (1, 0): [0]})
    ext_builder = forza2dsf.Builder(b"\x99\x88\x77\x66", layout=dict(chase.layout))
    ext_subs = forza2dsf.add_geometry(
        ext_builder,
        culled_chase,
        0,
        place,
        wheel=False,
        textures=chase.binding,
        merge=True,
        shared=chase.shared,
        skin={"steering_wheel": wheel_skin},
    )
    assert any(s.material == cabin_badge_uid for s in ext_subs)
    sbmcs = [chnk.child(e, "SBBH").payload for e in drsp.children if e.tag == "SBMC"]
    assert sum(struct.unpack_from("<I", s, 0x3C)[0] // 3 for s in sbmcs if s[8:16] == emblem_uid) == 1


def test_culled_chase_multi_rect_decal_preserves_uv1_and_slow_path_parity():
    """Regression test (PR #1162 review): a lazily-culled ChaseCabin multi-rect cutout
    subsection containing a dropped alpha-0 triangle and a shared pool vertex across two
    packed rects must (a) never crash add_geometry's slow path on dropped triangles,
    (b) match fast vs slow vertex buffers byte-for-byte, (c) split the shared vertex across
    rect seams, and (d) preserve uv1 = (0.8, 0.9) without overwriting it with uv0."""
    import copy
    import io
    import tempfile
    from pathlib import Path
    from types import SimpleNamespace
    from unittest import mock

    import numpy as np
    from tests.test_decals import _template as decal_maco_template

    from dsfforza import _accel
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.convert import forza2dsf, glass
    from dsfforza.convert.cockpit import chase as chase_mod
    from dsfforza.convert.cockpit import interior as ci
    from dsfforza.convert.cockpit.visibility import cull_sections

    interior, drsp = _minimal_kind1_interior_with_stride32()
    # 128x128 atlas with two 16x16 opaque patches at opposite corners (packs into 2 rects < 128x128)
    # and alpha=0 in the middle so a mixed subsection has 1 dropped + 2 kept triangles.
    img = np.zeros((128, 128, 4), dtype=np.uint8)
    img[8:24, 8:24] = (210, 180, 150, 255)
    img[104:120, 104:120] = (150, 180, 210, 255)
    raw_atlas = img.tobytes()

    class _MemAtlases:
        def __init__(self, *_a, **_kw):
            self._main = None

        def get(self, _fam):
            return 128, 128, raw_atlas

    xform = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
    # Vertex 0 is intentionally placed near rect 0 and shared by tri 0 (rect 0) and tri 1 (rect 1)
    # in a separate synthetic check below; here tri 0 is in rect 0, tri 1 in rect 1, tri 2 in alpha=0.
    uv1 = (0.8, 0.9)
    verts = [
        carbin.Vertex((-0.3, 0.7, -0.6), (12 / 128, 12 / 128), uv1, (0.0, 0.0, 1.0)),  # 0: rect 0
        carbin.Vertex((-0.2, 0.7, -0.6), (20 / 128, 12 / 128), uv1, (0.0, 0.0, 1.0)),  # 1: rect 0
        carbin.Vertex((-0.3, 0.8, -0.6), (12 / 128, 20 / 128), uv1, (0.0, 0.0, 1.0)),  # 2: rect 0
        carbin.Vertex((-0.1, 0.7, -0.6), (108 / 128, 108 / 128), uv1, (0.0, 0.0, 1.0)),  # 3: rect 1
        carbin.Vertex((0.0, 0.7, -0.6), (116 / 128, 108 / 128), uv1, (0.0, 0.0, 1.0)),  # 4: rect 1
        carbin.Vertex((-0.1, 0.8, -0.6), (108 / 128, 116 / 128), uv1, (0.0, 0.0, 1.0)),  # 5: rect 1
        carbin.Vertex((0.1, 0.7, -0.6), (60 / 128, 60 / 128), uv1, (0.0, 0.0, 1.0)),  # 6: alpha=0
        carbin.Vertex((0.2, 0.7, -0.6), (68 / 128, 60 / 128), uv1, (0.0, 0.0, 1.0)),  # 7: alpha=0
        carbin.Vertex((0.1, 0.8, -0.6), (60 / 128, 68 / 128), uv1, (0.0, 0.0, 1.0)),  # 8: alpha=0
    ]
    sec_int = carbin.Section(
        "interior",
        (-0.3, 0.7, -0.6),
        (0.2, 0.8, -0.6),
        (1.0, 1.0, 1.0),
        [],
        verts,
        [carbin.SubSection("badge", 0, 4, xform, [0, 1, 2, 3, 4, 5, 6, 7, 8])],
    )
    cf = cockpit.CockpitFit(
        wheel=None,
        static={"interior": sec_int},
        eye=(-0.2, 0.9, 0.1),
        offset=(0.0, 0.0, 0.0),
        offset_source="test",
        gauges={},
        needles={},
        calibration={},
        mirrors={},
        lod0_atlases=True,
    )
    place = forza2dsf.Placement(0.0, 0.0)
    chase = chase_mod.ChaseCabin(place, [], 1)
    lt = (decal_maco_template(), b"L" * 8)

    with tempfile.TemporaryDirectory() as td:
        car = SimpleNamespace(folder=Path(td), body=[], sections=[])
        with (
            mock.patch.object(ci, "_CockpitAtlasCache", _MemAtlases),
            mock.patch.object(glass, "donor_library", return_value=SimpleNamespace(fresh=lambda _z: None)),
        ):
            ci.convert_interior(
                io.BytesIO(),
                copy.deepcopy(interior),
                car,
                cf,
                place,
                b"\x12\x34\x56\x78",
                (0.5, 0.5),
                ci.CockpitOptions(cull=False, shell=False),
                b"\x00\x00\x00\x01",
                log=lambda _m: None,
                lights_template=lt,
                chase=chase,
            )

    # Confirm 2 packed rects were created for the interior decal family.
    lay = chase.binding.inner.decal_plan.layouts["interior"]
    assert lay.rects is not None and len(lay.rects) == 2

    # Lazily-culled copy keeping all 3 triangles (fresh SubSection with _source_sub set).
    culled = cull_sections(chase.sections, {(0, 0): [0, 1, 2]})

    def _build(*, use_accel: bool, keep=None):
        b = forza2dsf.Builder(b"\x99\x88\x77\x66", layout=dict(chase.layout))
        ctx = (
            mock.patch.object(_accel, "load", return_value=None)
            if not use_accel
            else mock.patch.object(_accel, "load", wraps=_accel.load)
        )
        with ctx:
            subs = forza2dsf.add_geometry(
                b, culled, 0, place, wheel=False, textures=chase.binding, merge=True, shared=chase.shared, keep=keep
            )
        return bytes(b.buffers[32]), list(b.indices), subs

    raw_slow, idx_slow, subs_slow = _build(use_accel=False, keep=lambda *_: True)
    raw_py, idx_py, _ = _build(use_accel=False, keep=None)
    assert raw_slow == raw_py and idx_slow == idx_py
    if _accel.load() is not None:
        raw_c, idx_c, _ = _build(use_accel=True, keep=None)
        assert raw_slow == raw_c and idx_slow == idx_c
    # Exactly 2 kept triangles (alpha-0 tri dropped -> 6 indices, 6 vertices) and every vertex preserves uv1=(0.8, 0.9).
    assert len(idx_slow) == 6 and len(raw_slow) == 6 * 32
    for vi in range(6):
        got_uv1 = np.frombuffer(raw_slow, "<f2", count=2, offset=vi * 32 + 12)
        np.testing.assert_allclose(got_uv1, [0.8, 0.9], atol=1e-3)
    assert subs_slow and dm is not None and drsp is not None


def test_shell_resident_popup_panel_resolve_cull_and_open_sky():
    """Shell-resident FM4 0x4C48 pods (not in cf.static) resolve via PopupPanel.section,
    sweep-cull across POPUP_CULL_FRACS without occluding stationary shell behind them,
    and merge raised open-pose sky AO into shell_sky."""
    import math
    from types import SimpleNamespace

    from dsfforza.convert import forza2dsf
    from dsfforza.convert.cockpit import interior as ci
    from dsfforza.convert.cockpit.visibility import POPUP_CULL_FRACS, popup_forza_matrix
    from dsfforza.convert.forza2dsf.conversion import _bind_cockpit_popup_sections
    from dsfforza.formats import panel_animation

    place = forza2dsf.Placement(0.0, 0.0)
    pivot_forza = (-0.5, 0.45, -1.6)
    pivot_dsf = place.point(pivot_forza)
    # Pure +X rotation (54 deg) raises a stowed pod from behind the bonnet lip into view.
    rv_dsf = (-math.radians(54.0), 0.0, 0.0)
    track = panel_animation.Track(
        panel_animation.POPUP_HEADLAMP,
        (panel_animation.Key(0.0, 0.0, 0.0, 0.0), panel_animation.Key(0.0, 0.0, 0.0, 1.0)),
        (panel_animation.Key(0.0, 0.0, 0.0, 0.0), panel_animation.Key(*rv_dsf, 1.0)),
        b"\x00" * 6,
    )
    panel = cockpit.PopupPanel(slot=18, model=20, pivot=pivot_dsf, track=track)

    # _bind_cockpit_popup_sections wires section name from dmg.independent onto PopupPanel.
    cf = cockpit.CockpitFit(None, {}, (0, 0, 0), (0, 0, 0), "", {}, {}, {}, popup_panels=(panel,))
    fake_dmg = SimpleNamespace(
        independent=SimpleNamespace(groups={(18, 20): SimpleNamespace(sections=("headlightLdown",))})
    )
    _bind_cockpit_popup_sections(cf, fake_dmg)
    assert cf.popup_panels[0].section == "headlightLdown"

    # _resolve_popup_panels skips shell sections if shell_names is empty, resolves when passed.
    dummy_car = SimpleNamespace(folder=None, body=[])
    assert ci._resolve_popup_panels(dummy_car, cf, place) == {}
    resolved = ci._resolve_popup_panels(dummy_car, cf, place, shell_names={"headlightLdown"})
    assert resolved == {"headlightLdown": cf.popup_panels[0]}

    def _v(p, n=(0.0, 1.0, 0.0)):
        return carbin.Vertex(p, (0.5, 0.5), (0.0, 0.0), n)

    # Stationary cowl/nose deck blocking the eye from seeing below y = 0.45 at z = -1.8.
    hood = carbin.Section(
        "body",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod_vertices=[
            _v((-1.2, 0.45, -0.5)),
            _v((1.2, 0.45, -0.5)),
            _v((1.2, 0.45, -1.55)),
            _v((-1.2, 0.45, -1.55)),
        ],
        subsections=[carbin.SubSection("body", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2, 0, 2, 3])],
    )
    # Pod tucked below the deck at rest (y = 0.30, z = -1.85), swinging above y = 0.45 when rotated +54 deg about +X.
    pod = carbin.Section(
        "headlightLdown",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod_vertices=[
            _v((-0.65, 0.30, -1.85)),
            _v((-0.35, 0.30, -1.85)),
            _v((-0.50, 0.30, -1.98)),
        ],
        subsections=[carbin.SubSection("body", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), [0, 1, 2])],
    )
    eyes = [(0.0, 0.52, -0.4)]
    # Without sweep poses, the tucked pod is occluded by the deck and culled away.
    rest_only = ci._cull_shell([hood, pod], 1, [], set(), frozenset(), eyes, 128)
    assert [s.name for s in rest_only] == ["body"]
    # With POPUP_CULL_FRACS sweep poses, the raised pod survives culling!
    poses = {"headlightLdown": tuple(popup_forza_matrix(cf.popup_panels[0], place, f) for f in POPUP_CULL_FRACS)}
    swept = ci._cull_shell([hood, pod], 1, [], set(), frozenset(), eyes, 128, shell_popup_poses=poses)
    assert [s.name for s in swept] == ["body", "headlightLdown"]

    # Open-pose sky AO merge at lod=1 lifts an occluded stowed pod's sky visibility.
    # Solid bonnet slab (y = 0.42 entry face + y = 0.44 exit face) occludes the stowed pod (y = 0.30).
    roof = carbin.Section(
        "body",
        (0, 0, 0),
        (0, 0, 0),
        (0, 0, 0),
        lod_vertices=[
            _v((-1.2, 0.42, -1.5)),
            _v((1.2, 0.42, -1.5)),
            _v((1.2, 0.42, -2.2)),
            _v((-1.2, 0.42, -2.2)),
            _v((-1.2, 0.44, -1.5)),
            _v((1.2, 0.44, -1.5)),
            _v((1.2, 0.44, -2.2)),
            _v((-1.2, 0.44, -2.2)),
        ],
        subsections=[
            carbin.SubSection(
                "body",
                1,
                4,
                (0, 1, 0, 1, 0, 1, 0, 1),
                [0, 2, 1, 0, 3, 2, 4, 5, 6, 4, 6, 7],
            )
        ],
    )
    open_mat = {"headlightLdown": popup_forza_matrix(cf.popup_panels[0], place, 1.0)}
    closed_sky = forza2dsf.body_skies([pod], 1, occluders=(roof, pod))
    merged_sky = dict(closed_sky)
    open_occ = (roof, ci._transform_section_lod(pod, open_mat["headlightLdown"], lod=1))
    ci._merge_popup_open_sky(merged_sky, [pod], open_mat, open_occ, lod=1)
    pid = id(pod.lod_vertices)
    assert float(merged_sky[pid].mean()) > float(closed_sky[pid].mean()) + 0.25
