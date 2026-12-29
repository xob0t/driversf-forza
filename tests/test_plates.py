"""Licence plate placement (src/dsfforza/convert/plates.py): the fallback plate
with no face to sit on (step 3) keeps off badges, lamps and section boundaries
(#159: the Mazda 2's front plate over its emblem and bonnet edge)."""

from __future__ import annotations

import itertools
import random

import numpy as np

from dsfforza.convert import plates as P

SIZE = (0.26, 0.12)


def quad(x0, x1, y0, y1, z, cls=1, name="bumperFa", feat=0):
    """Two triangles of a vertical rectangle facing +z (the front), DSF coordinates."""
    a, b, c, d = (x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)
    return [([a, b, c], cls, name, feat), ([a, c, d], cls, name, feat)]


def front_map(tris):
    return P.depth_map(tris, "front", (-0.6, 0.6), (-0.1, 1.0))


def test_plain_bumper_keeps_the_host_height():
    dm = front_map(quad(-0.5, 0.5, 0.0, 0.8, 2.0))
    y, _, note = P.fallback_height(dm, 0.40, SIZE)
    assert abs(y - 0.40) < 0.015
    assert note == "no flat face of plate size"


def test_plate_keeps_off_a_badge():
    # An emblem 1 cm proud of the bumper, at the host's plate height.
    tris = quad(-0.08, 0.08, 0.35, 0.45, 2.01, cls=4, feat=P.FEAT_BADGE) + quad(-0.5, 0.5, 0.0, 0.8, 2.0)
    dm = front_map(tris)
    y, _, _ = P.fallback_height(dm, 0.40, SIZE)
    # Clear of the badge: the plate's edge beyond the emblem's.
    assert y + SIZE[1] / 2 <= 0.355 or y - SIZE[1] / 2 >= 0.445, y


def test_plate_keeps_off_a_lamp():
    tris = quad(-0.3, 0.3, 0.30, 0.42, 2.005, cls=4, feat=P.FEAT_LAMP) + quad(-0.5, 0.5, 0.0, 0.8, 2.0)
    y, _, _ = P.fallback_height(front_map(tris), 0.36, SIZE)
    assert y + SIZE[1] / 2 <= 0.305 or y - SIZE[1] / 2 >= 0.415, y


def test_plate_stays_below_the_bonnet_shut_line():
    # Bumper face up to y 0.45, the bonnet above it a little further back.
    tris = quad(-0.5, 0.5, 0.0, 0.45, 2.0) + quad(-0.5, 0.5, 0.45, 0.8, 1.995, name="hooda")
    y, _, _ = P.fallback_height(front_map(tris), 0.44, SIZE)
    assert y + SIZE[1] / 2 <= 0.455, y


def test_plate_may_cross_a_grille():
    # A grille mesh across the whole bumper centre: a plate goes on it (bracket),
    # at the host's height.
    tris = quad(-0.3, 0.3, 0.1, 0.6, 2.0, cls=2, feat=P.FEAT_GRILLE) + quad(-0.5, 0.5, 0.0, 0.8, 2.01)
    y, _, _ = P.fallback_height(front_map(tris), 0.35, SIZE)
    assert abs(y - 0.35) < 0.015


def test_badge_band_is_grille_artwork():
    # A badge-technique band across the whole nose (the BMW M1's kidneys and grille
    # strip) is no emblem: when no solid bumper sits beside it, the plate stays at the
    # host's height on it and reports no hidden emblem.
    tris = quad(-0.45, 0.45, 0.0, 0.8, 2.002, cls=4, feat=P.FEAT_BADGE)
    y, _, note = P.fallback_height(front_map(tris), 0.40, SIZE)
    assert abs(y - 0.40) < 0.015 and "hides" not in note, (y, note)


def test_run_widths():
    import numpy as np

    mask = np.array([[0, 1, 1, 0, 1], [1, 1, 1, 1, 1]], bool)
    assert P.run_widths(mask).tolist() == [[0, 2, 2, 0, 1], [5, 5, 5, 5, 5]]


def test_feature_of_techniques():
    assert P.feature("badge") == P.FEAT_BADGE
    assert P.feature("emblem") == P.FEAT_BADGE
    assert P.feature("grille1_alpha") == P.FEAT_GRILLE
    assert P.feature("head_light") == P.FEAT_LAMP
    assert P.feature("lights_gls_tail_light") == P.FEAT_LAMP
    assert P.feature("body") == 0
    assert P.feature("plastic2") == 0


def slope(x0, x1, y0, y1, z0, z1, cls=1, name="bumperFa"):
    """Two triangles of a rectangle from (y0, z0) to (y1, z1) facing +z (the front)."""
    a, b, c, d = (x0, y0, z0), (x1, y0, z0), (x1, y1, z1), (x0, y1, z1)
    return [([a, b, c], cls, name, 0), ([a, c, d], cls, name, 0)]


def overhang(z_low):
    """A bumper face (y 0.30..0.6) standing 3.5 cm out over a face sloping back under it,
    from z 1.995 at y 0.30 to z_low at y 0.14: the bumper is a recess wall above it."""
    return quad(-0.5, 0.5, 0.30, 0.6, 2.03) + slope(-0.5, 0.5, 0.14, 0.30, z_low, 1.995)


def test_recess_search_rejects_a_face_under_an_overhang():
    # #179: the Golf GTI 16v Mk2's rear plate went under the bumper, facing the road
    # (tilt -0.73), and was invisible in game. Here the face under it tilts -0.52.
    host = P.HostPlate("front", (0.0, 0.2, 2.0), SIZE, (0, 0), 2)
    plate = P.plan_end(overhang(1.912), "front", host, 0.2, 0.0, 0.6)
    assert plate.tilt >= -0.4, plate


def test_recess_search_keeps_a_face_tilted_like_vanilla():
    # Facing down by 0.25 (14 degrees): within what vanilla plates do.
    host = P.HostPlate("front", (0.0, 0.2, 2.0), SIZE, (0, 0), 2)
    plate = P.plan_end(overhang(1.955), "front", host, 0.2, 0.0, 0.6)
    assert plate.source == "recess" and plate.surface == "bumperFa", plate
    assert -0.3 < plate.tilt < -0.2 and plate.centre[1] < 0.30, plate


def test_host_plate_facing_down_allows_its_tilt():
    # The vanilla Stratos's front plate faces down by 0.70: a port on it may too.
    host = P.HostPlate("front", (0.0, 0.2, 2.0), SIZE, (0, 0), 2, tilt=-0.7)
    plate = P.plan_end(overhang(1.912), "front", host, 0.2, 0.0, 0.6)
    assert plate.source == "recess" and plate.tilt < -0.5, plate


def curved_bumper(k, y0=0.0, y1=0.8, z=2.0, step=0.02):
    """A vertical bumper face curving back towards its sides: z = z - k x^2 (front)."""
    out = []
    xs = [-0.5 + step * i for i in range(int(round(1.0 / step)) + 1)]
    for x0, x1 in itertools.pairwise(xs):
        a, b = (x0, y0, z - k * x0 * x0), (x1, y0, z - k * x1 * x1)
        c, d = (x1, y1, z - k * x1 * x1), (x0, y1, z - k * x0 * x0)
        out += [([a, b, c], 1, "bumperFa", 0), ([a, c, d], 1, "bumperFa", 0)]
    return out


def test_fallback_plate_bends_round_a_curved_bumper():
    # #213: a flat plate pushed out to the bumper's centre stood off its sides by
    # k (w/2)^2 = 3.4 cm here; bent at its centre line (as vanilla plates on curved
    # bumpers are), its corners stand off by half that.
    host = P.HostPlate("front", (0.0, 0.4, 2.0), SIZE, (0, 0), 2)
    plate = P.plan_end(curved_bumper(2.0), "front", host, 0.4, 0.0, 0.6)
    assert plate.source == "host" and 0.1 < plate.bend <= P.BEND_MAX, plate
    w = SIZE[0] / 2
    for x in (-w, w):
        corner = plate.point(x, 0.0)
        surface = 2.0 - 2.0 * corner[0] ** 2
        assert 0 < corner[2] - surface < 0.017, (x, corner[2] - surface)


def test_plate_rests_flat_and_upright_on_a_flat_face():
    import numpy as np

    dm = front_map(quad(-0.5, 0.5, 0.0, 0.8, 2.0))
    rows, cols = slice(int(dm.row(0.46)), int(dm.row(0.34))), slice(int(dm.col(-0.13)), int(dm.col(0.13)))
    tilt, bend, d, gaps = P.rest(dm, rows, cols, (0.0, 0.4), np.isfinite(dm.depth[rows, cols]))
    assert (tilt, bend) == (0.0, 0.0) and abs(d + 2.0) < 1e-6 and gaps.max() < 1e-6


def _lod_depth(tris) -> float:
    """lod_depths of a flat rear plate at (s, y) = (0, 0.5), d -2.0, over LOD 4's `tris`."""
    import numpy as np

    plate = P.Plate("rear", (0.0, 0.5), SIZE, 0.0, -2.0, "pocket", "bumperRa")
    corners = np.array([t[0] for t in tris], float).reshape(-1, 3, 3)
    P.lod_depths(plate, None, [4], None, cache={4: (tris, corners)})
    return plate.lod_depth[4]


def test_coarse_lod_triangle_spanning_the_plate_moves_it_out():
    # #595: one LOD-4 panel triangle 3 cm nearer than the plate covers it with every corner
    # far from it, (s, y) (-0.4, 0.3), (0.4, 0.3), (0, 0.8); DSF x = -s at the rear
    z = -2.03
    panel = [((0.4, 0.3, z), (-0.4, 0.3, z), (0.0, 0.8, z)), 1, "bumperRa", 0]
    assert abs(_lod_depth([tuple(panel)]) - (z - P.PROUD)) < 1e-9
    # control: the same surface split at the plate's centre, a corner on the plate
    c = (0.0, 0.5, z)
    split = [((a, b, c), 1, "bumperRa", 0) for a, b in itertools.pairwise(panel[0] + (panel[0][0],))]
    assert abs(_lod_depth(split) - (z - P.PROUD)) < 1e-9


def test_bent_plate_section():
    # Two panels with the plate's UV split at its centre line, wound outwards.
    plate = P.Plate("rear", (0.0, 0.3), SIZE, 0.1, -2.0, "host", "bumperRa", bend=0.15)
    section = P.plate_section(plate, 3, [1])
    sub = section.subsections[0]
    assert len(sub.indices) == 12 and len(section.lod_vertices) == 6
    us = sorted({round(v.uv0[0], 4) for v in section.lod_vertices})
    assert us == [P.PLATE_UV[0], round((P.PLATE_UV[0] + P.PLATE_UV[2]) / 2, 4), P.PLATE_UV[2]]
    for t in range(0, 12, 3):
        a, b, c = (section.lod_vertices[i].position for i in sub.indices[t : t + 3])
        n = [
            (b[1] - a[1]) * (c[2] - a[2]) - (b[2] - a[2]) * (c[1] - a[1]),
            0,
            (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]),
        ]
        assert n[2] < 0, n  # rear plate: faces -z
    # The centre line is nearest the viewer (smallest d = z at the rear); the sides turn back.
    mid = [v.position[2] for v in section.lod_vertices if abs(v.position[0]) < 1e-9]
    side = [v.position[2] for v in section.lod_vertices if abs(v.position[0]) > 0.1]
    assert max(mid) < min(side) + 0.02 and min(side) > min(mid)


def test_fallback_hides_no_badge_where_it_can():
    # #241: a small emblem flush with the bumper at the host's height costs less to
    # cover (0.5 x ~1%) than the 7 cm it takes to clear it (0.1 per metre); a height
    # that hides nothing still comes first.
    tris = quad(-0.02, 0.02, 0.398, 0.408, 2.0, cls=4, feat=P.FEAT_BADGE) + quad(-0.5, 0.5, 0.0, 0.8, 2.0)
    y, _, note = P.fallback_height(front_map(tris), 0.40, SIZE)
    assert y + SIZE[1] / 2 <= 0.40 or y - SIZE[1] / 2 >= 0.41, (y, note)
    assert "hides" not in note


def test_plate_keeps_clear_of_lamp_covers_beside_it():
    # #259: two lamp covers 0.27 m apart at the host's height (the Viper GTS-R's nose):
    # a plate between them would touch both, so it goes on the bumper face under them.
    tris = (
        quad(-0.45, -0.135, 0.30, 0.55, 2.005, cls=4, feat=P.FEAT_LAMP)
        + quad(0.135, 0.45, 0.30, 0.55, 2.005, cls=4, feat=P.FEAT_LAMP)
        + quad(-0.5, 0.5, 0.0, 0.8, 2.0)
    )
    y, _, _ = P.fallback_height(front_map(tris), 0.42, SIZE)
    assert y + SIZE[1] / 2 <= 0.30 - P.LAMP_MARGIN + 0.005 or y - SIZE[1] / 2 >= 0.55, y


def test_plate_on_a_lamp_panel_is_dropped():
    # #251: the only face near the host's height is a panel of lamps (the ARX-01b's rain
    # light between its diffusers, open above and below): no plate at that end.
    # Behind it, 0.5 m back, the car's insides (no mounting face).
    tris = quad(-0.4, 0.4, 0.30, 0.44, 2.0, cls=4, feat=P.FEAT_LAMP) + quad(-0.4, 0.4, 0.0, 0.8, 1.5, cls=0)
    host = P.HostPlate("front", (0.0, 0.37, 2.0), SIZE, (0, 0), 2)
    try:
        P.plan_end(tris, "front", host, 0.37, -0.1, 0.6)
    except ValueError as error:  # plan() reports the end as "none"
        assert "lamps" in str(error)
    else:
        raise AssertionError("a plate on the lamp panel")


def test_dilate():
    import numpy as np

    mask = np.zeros((5, 5), bool)
    mask[2, 2] = True
    assert P.dilate(mask, 1).sum() == 9 and P.dilate(mask, 2).all()
    assert P.dilate(mask, 0).sum() == 1


def lettering(y0, y1, x0=-0.28, x1=0.28, z=2.004, step=0.08):
    """Badge strokes 1 cm wide every `step` (spaced letters), proud of the bumper."""
    out = []
    x = x0
    while x < x1:
        out += quad(x, x + 0.01, y0, y1, z, cls=4, feat=P.FEAT_BADGE)
        x += step
    return out


def test_lamp_margin_moves_no_plate_onto_lettering():
    # The Evora Type 124's rear: a small rain light over the plate's top edge at the
    # host's height, letters above it and no face below the bumper. Kept 2 cm clear of
    # the lamp, the plate would go up over the letters; it stays at the host's height.
    tris = (
        quad(-0.1, 0.1, 0.42, 0.46, 2.005, cls=4, feat=P.FEAT_LAMP)
        + lettering(0.47, 0.56)
        + quad(-0.5, 0.5, 0.30, 0.6, 2.0)
        + quad(-0.5, 0.5, 0.0, 0.30, 1.5, cls=0)
    )
    y, _, _ = P.fallback_height(front_map(tris), 0.37, SIZE)
    assert abs(y - 0.37) < 0.015, y


def rear_quad(x0, x1, y0, y1, z, cls=1, name="trunk", feat=0):
    """Two triangles of a vertical rectangle facing -z (the rear), DSF coordinates."""
    a, b, c, d = (x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)
    return [([a, b, c], cls, name, feat), ([a, c, d], cls, name, feat)]


def framed(x0, x1, y0, y1, z, outer=(-0.8, 0.8, 0.6, 1.2), name="trunk"):
    """A face at z (rear) over `outer` (x0, x1, y0, y1) with a hole x0..x1 x y0..y1."""
    ox0, ox1, oy0, oy1 = outer
    return (
        rear_quad(ox0, ox1, y1, oy1, z, name=name)
        + rear_quad(ox0, ox1, oy0, y0, z, name=name)
        + rear_quad(ox0, x0, y0, y1, z, name=name)
        + rear_quad(x1, ox1, y0, y1, z, name=name)
    )


def boot_lid_pocket(depth=0.015, width=0.54, y0=0.70, y1=0.88):
    """A rear face at z -2.0 with a pocket `depth` deep in it (the E46 M3's boot lid:
    0.54 x 0.18 m), and a bumper face below standing 8 cm further out with a crease
    (a 1 cm step back) at the host's plate height."""
    floor = rear_quad(-width / 2, width / 2, y0, y1, -2.0 + depth)
    bumper = rear_quad(-0.8, 0.8, 0.30, 0.45, -2.08, name="bumperRa") + rear_quad(
        -0.8, 0.8, 0.45, 0.60, -2.07, name="bumperRa"
    )
    return floor + bumper + framed(-width / 2, width / 2, y0, y1, -2.0)


def test_pocket_wider_than_the_host_plate():
    # #408: the E46 M3's boot-lid pocket is twice the host's plate width; a window of
    # the host's size touches its wall above only, as a crease in the bumper does, and
    # the host's bumper plate height chose the crease. The pocket is measured whole.
    dm = P.depth_map(boot_lid_pocket(), "rear", (-0.9, 0.9), (0.0, 1.2))
    found = P.pockets(dm, 0.0)
    assert len(found) == 1, found
    pocket = found[0]
    assert abs(pocket.centre[1] - 0.79) < 0.015 and abs(pocket.centre[0]) < 0.01, pocket
    assert abs(pocket.size[0] - 0.54) < 0.025 and abs(pocket.size[1] - 0.18) < 0.025, pocket
    host = P.HostPlate("rear", (0.0, 0.45, -2.1), SIZE, (0, 0), 2)
    plate = P.plan_end(boot_lid_pocket(), "rear", host, 0.45, 0.0, 0.9)
    assert plate.source == "pocket" and abs(plate.centre[1] - 0.79) < 0.015, plate
    assert plate.surface == "trunk" and abs(plate.depth - (-2.0 + 0.015 - P.PROUD)) < 0.002, plate


def test_deep_opening_is_no_pocket():
    # A diffuser channel or an exhaust surround: walls 30 cm deep.
    host = P.HostPlate("rear", (0.0, 0.45, -2.1), SIZE, (0, 0), 2)
    plate = P.plan_end(boot_lid_pocket(depth=0.3), "rear", host, 0.45, 0.0, 0.9)
    assert plate.source != "pocket", plate


def test_pocket_lower_than_the_plate_is_none():
    # A slot 8 cm tall (the C5R's lower valance) holds no plate: vanilla's smallest is
    # 0.101 m tall.
    dm = P.depth_map(boot_lid_pocket(y0=0.75, y1=0.83), "rear", (-0.9, 0.9), (0.0, 1.2))
    assert P.pockets(dm, 0.0) == []


def test_plate_lamp_picks_its_pocket():
    # Two pockets: the boot lid's, seen from more centre-line rows, holds the plate
    # unless a plate lamp lights the other (a strip in its upper wall).
    upper = boot_lid_pocket()[:2] + framed(-0.27, 0.27, 0.70, 0.88, -2.0)
    lower = rear_quad(-0.2, 0.2, 0.33, 0.45, -2.065, name="bumperRa") + framed(
        -0.2, 0.2, 0.33, 0.45, -2.08, outer=(-0.8, 0.8, 0.30, 0.60), name="bumperRa"
    )
    dm = P.depth_map(upper + lower, "rear", (-0.9, 0.9), (0.0, 1.2))
    found = P.pockets(dm, 0.0)
    assert len(found) == 2, found
    assert abs(P.choose_pocket(found, 0.40).centre[1] - 0.79) < 0.015
    lamp = (-0.15, 0.15, 0.455, 0.465)
    assert abs(P.choose_pocket(found, 0.40, [lamp]).centre[1] - 0.39) < 0.015


def test_plate_slides_off_a_badge_in_its_pocket():
    # The ix20's tailgate pocket: 0.30 m tall, its badge in the upper part; the plate
    # goes below the badge, not over it at the pocket's centre.
    badge = rear_quad(-0.05, 0.05, 0.86, 0.92, -1.99, cls=4, feat=P.FEAT_BADGE)
    tris = badge + boot_lid_pocket(y0=0.65, y1=0.95)
    dm = P.depth_map(tris, "rear", (-0.9, 0.9), (0.0, 1.2))
    (pocket,) = P.usable_pockets(P.pockets(dm, 0.0))
    s, y = P.place_in_pocket(dm, pocket, SIZE)
    assert abs(s) < 0.01 and y + SIZE[1] / 2 <= 0.86 + 0.006, (y, pocket)


# --- depth_map and window_triangles equivalence ------------------------------------------


def _depth_map_reference(tris, end: str, s_range, y_range) -> P.DepthMap:
    """The original loop: one triangle at a time, a strict `<` z-buffer."""
    s0, s1 = s_range
    y0, y1 = y_range
    width, height = max(1, int(round((s1 - s0) / P.PX))), max(1, int(round((y1 - y0) / P.PX)))
    depth = np.full((height, width), np.inf)
    cls = np.zeros((height, width), np.int8)
    sec = np.full((height, width), -1, np.int32)
    feat = np.zeros((height, width), np.int8)
    names: list = []
    index: dict = {}
    for pts, c, name, f in tris:
        v = [P.view_coords(end, p) for p in pts]
        q = [(a[0] - s0) / P.PX for a in v]
        r = [(y1 - a[1]) / P.PX for a in v]
        area = (q[1] - q[0]) * (r[2] - r[0]) - (r[1] - r[0]) * (q[2] - q[0])
        if abs(area) < 1e-9:
            continue
        cx0, cx1 = max(int(min(q)), 0), min(int(max(q)) + 1, width)
        cy0, cy1 = max(int(min(r)), 0), min(int(max(r)) + 1, height)
        if cx0 >= cx1 or cy0 >= cy1:
            continue
        xs, ys = np.meshgrid(np.arange(cx0, cx1) + 0.5, np.arange(cy0, cy1) + 0.5)
        w0 = ((q[1] - xs) * (r[2] - ys) - (r[1] - ys) * (q[2] - xs)) / area
        w1 = ((q[2] - xs) * (r[0] - ys) - (r[2] - ys) * (q[0] - xs)) / area
        w2 = 1 - w0 - w1
        inside = (w0 >= -1e-6) & (w1 >= -1e-6) & (w2 >= -1e-6)
        if not inside.any():
            continue
        d = w0 * v[0][2] + w1 * v[1][2] + w2 * v[2][2]
        win = depth[cy0:cy1, cx0:cx1]
        better = inside & (d < win)
        if not better.any():
            continue
        win[better] = d[better]
        cls[cy0:cy1, cx0:cx1][better] = c
        feat[cy0:cy1, cx0:cx1][better] = f
        if name not in index:
            index[name] = len(names)
            names.append(name)
        sec[cy0:cy1, cx0:cx1][better] = index[name]
    return P.DepthMap(end, s0, y1, depth, cls, sec, names, feat)


def _same_depth_map(a: P.DepthMap, b: P.DepthMap) -> None:
    assert (a.end, a.s0, a.y1, a.names) == (b.end, b.s0, b.y1, b.names)
    for f in ("depth", "cls", "sec", "feat"):
        x, y = getattr(a, f), getattr(b, f)
        assert x.dtype == y.dtype and x.shape == y.shape and x.tobytes() == y.tobytes(), f


def _plate_scene(rng: random.Random, n: int) -> list:
    tris = []
    for _ in range(n):
        c = [rng.uniform(-1.0, 1.0), rng.uniform(-0.1, 1.8), rng.uniform(-2.5, 2.5)]
        size = rng.choice([0.002, 0.01, 0.03, 0.2, 1.5])
        pts = [tuple(c[a] + rng.uniform(-size, size) for a in range(3)) for _ in range(3)]
        if rng.random() < 0.05:
            pts[2] = pts[1]
        if rng.random() < 0.15 and tris:
            pts = list(rng.choice(tris)[0])
        if rng.random() < 0.1:
            pts = [tuple(round(x / P.PX * 2) * P.PX / 2 for x in p) for p in pts]
        tris.append((pts, rng.randint(0, 5), f"s{rng.randint(0, 80)}", rng.randint(0, 4)))
    return tris


def test_depth_map_matches_the_loop():
    rng = random.Random(11)
    chunk = P.DEPTH_CHUNK
    try:
        for _ in range(40):
            P.DEPTH_CHUNK = rng.choice([1, 7, 300, chunk])
            tris = _plate_scene(rng, rng.choice([0, 1, 5, 60, 400]))
            end = rng.choice(["rear", "front"])
            s = rng.uniform(0.05, 0.9)
            y0 = rng.uniform(-0.2, 0.6)
            ranges = rng.choice([((-s, s), (y0, y0 + 1.5)), ((0.1, 0.1 + s / 3), (y0, y0 + 0.12))])
            _same_depth_map(_depth_map_reference(tris, end, *ranges), P.depth_map(tris, end, *ranges))
    finally:
        P.DEPTH_CHUNK = chunk


def test_lod_depths_filter_drops_nothing_the_map_draws():
    rng = random.Random(5)
    for _ in range(30):
        tris = _plate_scene(rng, 200)
        corners = np.array([t[0] for t in tris], float).reshape(-1, 3, 3)
        end = rng.choice(["rear", "front"])
        s, y, w, h = rng.uniform(-0.5, 0.5), rng.uniform(0, 1.2), rng.uniform(0.1, 0.5), rng.uniform(0.05, 0.3)
        window = (s - w / 2, s + w / 2), (y - h / 2, y + h / 2)
        kept = [tris[i] for i in P.window_triangles(corners, end, *window)]
        assert len(kept) < len(tris)
        _same_depth_map(P.depth_map(kept, end, *window), P.depth_map(tris, end, *window))


def test_forza_mesh_keeps_forza_quad_size():
    # Forza numberplate quads use their own dimensions rather than scaling host.size up to 1.3x
    # (e.g. KEN_T440_12 front 0.40 x 0.22 m on a 0.26 x 0.12 m host, BUS_TOUR_12 rear 0.46 x 0.24 m).
    host = P.HostPlate("front", (0.0, 0.5, 2.0), (0.256, 0.123), (0, 0), 2)
    q = [
        [(-0.20, 0.40, 2.0), (0.20, 0.40, 2.0), (0.20, 0.62, 2.0)],
        [(-0.20, 0.40, 2.0), (0.20, 0.62, 2.0), (-0.20, 0.62, 2.0)],
    ]
    plate = P.plan_end([], "front", host, 0.5, 0.0, 0.6, forza_mesh=(1, q, "bumperFa"))
    assert plate.source == "forza-mesh"
    assert abs(plate.size[0] - 0.40) < 1e-6 and abs(plate.size[1] - 0.22) < 1e-6


def test_host_size_not_clamped_above_0_45():
    # Vanilla 246 (Bus 01) carries a genuine 0.460 x 0.230 m rear plate.
    host = P.HostPlate("rear", (0.0, 0.5, -2.0), (0.46, 0.23), (0, 0), 2)
    plate = P.plan_end(rear_quad(-0.8, 0.8, 0.1, 0.9, -2.0), "rear", host, 0.5, 0.0, 0.9)
    assert abs(plate.size[0] - 0.46) < 1e-6 and abs(plate.size[1] - 0.23) < 1e-6


def test_bend_max_reaches_vanilla_half_bend():
    # Vanilla 158 ('68 Camaro) front plate turns 23.65 deg between halves (tan(11.825 deg) = 0.2094).
    assert P.BEND_MAX == 0.21
    host = P.HostPlate("front", (0.0, 0.4, 2.0), SIZE, (0, 0), 2)
    plate = P.plan_end(curved_bumper(4.0), "front", host, 0.4, 0.0, 0.6)
    assert plate.source == "host" and abs(plate.bend - 0.21) < 1e-6, plate


def test_lamp_beside_measured_reach():
    pocket = P.Pocket((0.0, 0.6), (0.50, 0.16), ("wall", "wall", "wall", "wall"), 0.0, 1.0, (0.03, 0.03, 0.03, 0.03))
    # Side lamp 1.3 cm outside left wall (Firebird 77) and upper lamp 2.7 cm above top wall match.
    assert P.lamp_beside(pocket, [(-0.28, -0.263, 0.55, 0.65)])
    assert P.lamp_beside(pocket, [(-0.10, 0.10, 0.707, 0.72)])
    # Distant unlit pockets (dx = 3.8 cm or dy = 7.5 cm) do not match.
    assert not P.lamp_beside(pocket, [(-0.32, -0.288, 0.55, 0.65)])
    assert not P.lamp_beside(pocket, [(-0.10, 0.10, 0.755, 0.77)])


def test_off_centre_upper_pocket_rejected_for_centred_lower_pocket():
    # A wider/taller upper pocket offset 15 cm from x = 0 must not beat a centred lower pocket.
    upper_off = rear_quad(-0.10, 0.40, 0.72, 0.94, -1.985, name="trunk") + framed(
        -0.10, 0.40, 0.72, 0.94, -2.0, outer=(-0.8, 0.8, 0.68, 1.05), name="trunk"
    )
    lower_cen = rear_quad(-0.20, 0.20, 0.36, 0.50, -1.985, name="bumperRa") + framed(
        -0.20, 0.20, 0.36, 0.50, -2.0, outer=(-0.8, 0.8, 0.30, 0.68), name="bumperRa"
    )
    host = P.HostPlate("rear", (0.0, 0.55, -2.0), SIZE, (0, 0), 2)
    plate = P.plan_end(upper_off + lower_cen, "rear", host, 0.55, 0.0, 0.9)
    assert plate.source == "pocket" and abs(plate.centre[0]) <= P.POCKET_OFF_CENTRE, plate
    assert abs(plate.centre[1] - 0.43) < 0.02, plate


def test_degenerate_and_non_finite_plate_dimensions_rejected():
    # Zero-width / non-positive / non-finite host plate sizes raise ValueError cleanly (no ZeroDivisionError).
    for bad_size in ((0.0, 0.12), (0.26, 0.0), (-0.26, 0.12), (float("nan"), 0.12), (0.26, float("inf"))):
        host = P.HostPlate("rear", (0.0, 0.5, -2.0), bad_size, (0, 0), 2)
        try:
            P.plan_end(boot_lid_pocket(), "rear", host, 0.5, 0.0, 0.9)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted invalid host size {bad_size}")

    # Degenerate (zero-width or zero-height) and non-finite Forza numberplate meshes raise ValueError cleanly.
    ok_host = P.HostPlate("front", (0.0, 0.5, 2.0), SIZE, (0, 0), 2)
    zero_w = [[(0.0, 0.4, 2.0), (0.0, 0.4, 2.0), (0.0, 0.6, 2.0)]]
    zero_h = [[(-0.15, 0.5, 2.0), (0.15, 0.5, 2.0), (0.0, 0.5, 2.0)]]
    non_fin = [[(-0.15, float("nan"), 2.0), (0.15, 0.4, 2.0), (0.15, 0.6, 2.0)]]
    for label, mesh in (("zero_w", zero_w), ("zero_h", zero_h), ("non_fin", non_fin), ("empty", [])):
        try:
            P.plan_end([], "front", ok_host, 0.5, 0.0, 0.6, forza_mesh=(1, mesh, "bumperFa"))
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted invalid forza_mesh {label}")


def _lamp_section(tris_pts, normal, name="bumperRa"):
    """Build a minimal Forza-space carbin.Section with technique `numplate` at LOD 1."""
    from dsfforza.formats import carbin

    verts = []
    idx = []
    for tri in tris_pts:
        for p in tri:
            idx.append(len(verts))
            verts.append(carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), normal, b"\x00\x00\x00\x00"))
    sub = carbin.SubSection("numplate", 1, 4, (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0), idx)
    return carbin.Section(name, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), verts, verts, [sub], 3)


def test_lamp_aim_reads_down_up_inward_and_closed_housing():
    from types import SimpleNamespace

    place = SimpleNamespace(dy=0.0, dz=0.0, point=lambda p: (-p[0], p[1], -p[2]))
    # Rear in Forza coords has +z (DSF -z < z_mid = 0.0); view s = +x_forza, ns = +nx_forza.
    down = _lamp_section([[(-0.15, 0.5, 2.0), (0.15, 0.5, 2.0), (0.0, 0.5, 1.95)]], (0.0, -1.0, 0.0))
    assert P.lamp_aim([down], "rear", place, 0.0) == "down"
    assert abs(P.lamp_height([(-0.15, 0.15, 0.50, 0.51)], 0.12, "down") - (0.50 - 0.06 - P.PX)) < 1e-9

    # Upward bumper-mounted plate lamps (BMW_2002Turbo_73): plate goes ABOVE the lamp.
    up = _lamp_section([[(-0.15, 0.2, 2.0), (0.15, 0.2, 2.0), (0.0, 0.2, 1.95)]], (0.0, 0.85, 0.2))
    assert P.lamp_aim([up], "rear", place, 0.0) == "up"
    assert abs(P.lamp_height([(-0.15, 0.15, 0.20, 0.21)], 0.12, "up") - (0.21 + 0.06 + P.PX)) < 1e-9

    # Flanking side lamps in one subsection (RUF_Yellowbird_87 / EAE_Speedster_12):
    # left lamp at s = -0.25 shines +s (+nx_forza), right lamp at s = +0.25 shines -s (-nx_forza).
    left = _lamp_section([[(-0.25, 0.30, 2.0), (-0.25, 0.34, 2.0), (-0.25, 0.32, 1.95)]], (0.98, 0.0, 0.0))
    right = _lamp_section([[(0.25, 0.30, 2.0), (0.25, 0.34, 2.0), (0.25, 0.32, 1.95)]], (-0.98, 0.0, 0.0))
    assert P.lamp_aim([left, right], "rear", place, 0.0) == "inward"
    assert abs(P.lamp_height([(-0.25, 0.25, 0.30, 0.34)], 0.12, "inward") - 0.32) < 1e-9

    # Closed 3D housing whose opposing faces cancel out falls back to box aspect.
    closed = [
        _lamp_section([[(-0.1, 0.5, 2.0), (0.1, 0.5, 2.0), (0.0, 0.5, 1.95)]], (0.0, 1.0, 0.0)),
        _lamp_section([[(-0.1, 0.5, 2.0), (0.1, 0.5, 2.0), (0.0, 0.5, 1.95)]], (0.0, -1.0, 0.0)),
    ]
    assert P.lamp_aim(closed, "rear", place, 0.0) == ""
    assert abs(P.lamp_height([(-0.1, 0.1, 0.50, 0.51)], 0.12, "") - (0.50 - 0.06 - P.PX)) < 1e-9


def test_emblem_blocked_pocket_rejected_while_keyhole_pocket_kept():
    # Pocket (0.54 x 0.13 m) with a large central emblem (> POCKET_EMBLEM_DROP) cannot be
    # cleared inside the pocket (BMW_Z4GT3_10 / FER_FXX_05); it is rejected and falls
    # through to the clean face below.
    pocket = boot_lid_pocket(width=0.54, y0=0.72, y1=0.85)
    big_badge = rear_quad(-0.06, 0.06, 0.74, 0.83, -1.988, cls=4, feat=P.FEAT_BADGE)
    host = P.HostPlate("rear", (0.0, 0.45, -2.1), SIZE, (0, 0), 2)
    plate = P.plan_end(pocket + big_badge, "rear", host, 0.45, 0.0, 0.9)
    assert plate.source != "pocket" and plate.centre[1] < 0.65, plate

    # Real plate pocket with a small internal keyhole/bezel (<= POCKET_EMBLEM_DROP, e.g.
    # CHE_CorvetteZR1_70 / FOR_Pinto_71) stays full-sized in its pocket.
    small_badge = rear_quad(-0.02, 0.02, 0.77, 0.80, -1.988, cls=4, feat=P.FEAT_BADGE)
    plate_kept = P.plan_end(pocket + small_badge, "rear", host, 0.45, 0.0, 0.9)
    assert plate_kept.source == "pocket" and abs(plate_kept.centre[1] - 0.785) < 0.02, plate_kept


def test_pocket_shrinks_above_vanilla_min_to_clear_protruding_upper_badge():
    # A large host plate (0.35 x 0.15 m) filling a 0.56 x 0.17 m pocket whose upper lip
    # holds a protruding badge 5 cm closer than the floor (BMW_M5_12): shrinking slightly
    # (staying >= VANILLA_MIN_PLATE) clears the badge and keeps the plate flush on the floor.
    pocket = boot_lid_pocket(depth=0.05, width=0.56, y0=0.70, y1=0.87)
    upper_badge = rear_quad(-0.04, 0.04, 0.85, 0.91, -2.005, cls=4, feat=P.FEAT_BADGE)
    host = P.HostPlate("rear", (0.0, 0.78, -2.0), (0.35, 0.15), (0, 0), 2)
    plate = P.plan_end(pocket + upper_badge, "rear", host, 0.78, 0.0, 0.9)
    assert plate.source == "pocket", plate
    assert plate.size[0] >= P.VANILLA_MIN_PLATE[0] and plate.size[1] >= P.VANILLA_MIN_PLATE[1], plate
    assert plate.centre[1] + plate.size[1] / 2 <= 0.852, plate
    # Flush with the pocket floor (-1.95 - PROUD), not pushed 5 cm out by the upper badge (-2.005).
    assert abs(plate.depth - (-1.95 - P.PROUD)) < 0.005, plate


def test_pocket_size_respects_both_wall_pairs_even_for_large_host_plates():
    # 100 mm is the lowest accepted height on the 10 mm grid. The old 70%
    # floor exceeded the remaining 85 mm even for the standard rear plate.
    standard = P.STANDARD_PLATE_SIZE["rear"]
    bus = (0.46044921875, 0.230224609375)  # vanilla 246, mask 4
    for base, width, height in (
        (standard, 0.40, 0.10),
        (bus, 0.40, 0.10),
        (bus, 0.22, 0.18),
        (standard, 0.54, 0.18),
    ):
        tris = boot_lid_pocket(width=width, y1=0.70 + height)
        host = P.HostPlate("rear", (0.0, 0.45, -2.1), base, (0, 0), 2)
        plate = P.plan_end(tris, "rear", host, 0.45, 0.0, 0.9)
        assert plate.source == "pocket"
        room_w, room_h = width - P.POCKET_ROOM[0], height - P.POCKET_ROOM[1]
        w, h = plate.size
        assert w <= room_w + 1e-12 and h <= room_h + 1e-12
        assert abs(w / h - base[0] / base[1]) < 1e-12
        assert plate.size == base or min(abs(w - room_w), abs(h - room_h)) < 1e-12
        assert abs(plate.depth - (-2.0 + 0.015 - P.PROUD)) < 1e-9


def test_window_walk_stopped_by_seams_keeps_its_scale_floor():
    # Two short seams leave ten cells between them on the centre column.
    # The walk sees the same 85 mm of room as the pocket above, but the
    # rest of this flat face continues above and below the window.
    base = P.STANDARD_PLATE_SIZE["rear"]
    tris = rear_quad(-0.8, 0.8, 0.3, 1.1, -2.0)
    dm = P.depth_map(tris, "rear", (-0.9, 0.9), (0.0, 1.2))
    j = int(dm.col(0.0))
    for y in (0.645, 0.755):
        dm.cls[round(dm.row(y)), j : j + 2] = 0
    source, _, _, size, _ = P.window_search(dm, base, 0.70, 0.0, P.FACE_DOWN)
    assert source == "flat"
    assert size == (base[0] * 0.7, base[1] * 0.7)


def test_pocket_badge_clearance_uses_vanilla_dimensions_for_a_large_host():
    # A badge across the top of the floor can only be cleared below 70% of
    # the bus plate. The resulting plate still exceeds both vanilla minima.
    tris = boot_lid_pocket(width=0.54, y1=0.90)
    tris += rear_quad(-0.06, 0.06, 0.84, 0.90, -1.99, cls=4, feat=P.FEAT_BADGE)
    dm = P.depth_map(tris, "rear", (-0.9, 0.9), (0.0, 1.2))
    (pocket,) = P.pockets(dm, 0.0)
    base = (0.46044921875, 0.230224609375)  # vanilla 246
    _, (w, h), hidden = P._fit_in_pocket(dm, pocket, base, P._pocket_hidden(dm))
    assert hidden == 0.0
    assert w >= P.VANILLA_MIN_PLATE[0] and h >= P.VANILLA_MIN_PLATE[1]
    assert h < P.WINDOW_MIN_FIT * base[1]


def test_pocket_exact_cells_ignore_protruding_side_walls_outside_plate():
    # Narrow deep pocket (0.22 x 0.14 m, walls 12 cm deep; PAG_ZondaCinque_09): the
    # 0.20 m plate fits inside the walls, so cells just outside the plate rectangle must
    # not pull its depth 12 cm out into mid-air.
    floor = rear_quad(-0.11, 0.11, 0.30, 0.44, -2.00, name="bumperRa")
    walls = framed(-0.11, 0.11, 0.30, 0.44, -2.12, outer=(-0.8, 0.8, 0.10, 0.70), name="bumperRa")
    host = P.HostPlate("rear", (0.0, 0.37, -2.0), SIZE, (0, 0), 2)
    plate = P.plan_end(floor + walls, "rear", host, 0.37, 0.0, 0.9)
    assert plate.source == "pocket", plate
    assert abs(plate.depth - (-2.00 - P.PROUD)) < 0.005, plate


def test_fallback_avoids_wing_and_exhaust_sections():
    # #277: a protruding wing or exhaust at the host height must not win face_cells cover
    # over a clean body face nearby (MAZ_Furai_08 exhausta, PEU_3_905EVO_93 winga).
    for feat, name in ((P.FEAT_EXHAUST, "exhausta"), (P.FEAT_WING, "winga")):
        tris = (
            rear_quad(-0.20, 0.20, 0.34, 0.46, -2.06, cls=2, name=name, feat=feat)
            + rear_quad(-0.50, 0.50, 0.10, 0.32, -2.00, cls=1, name="bumperRa", feat=0)
            + rear_quad(-0.50, 0.50, 0.48, 0.70, -1.60, cls=1, name="trunk", feat=0)
        )
        dm = P.depth_map(tris, "rear", (-0.6, 0.6), (0.0, 0.9))
        y, _, _ = P.fallback_height(dm, 0.40, SIZE)
        assert y + SIZE[1] / 2 <= 0.33, (name, y)


def test_fallback_drops_plate_when_only_wing_or_exhaust_face_exists():
    # #277: when the only surface near the host height is a narrow wing blade or exhaust
    # (open bay behind, cls=0), no plate is mounted there.
    for feat, name in ((P.FEAT_WING, "winga"), (P.FEAT_EXHAUST, "exhausta")):
        tris = rear_quad(-0.4, 0.4, 0.36, 0.44, -2.20, cls=2, name=name, feat=feat) + rear_quad(
            -0.4, 0.4, 0.0, 0.8, -1.60, cls=0, name="body", feat=0
        )
        host = P.HostPlate("rear", (0.0, 0.40, -2.2), SIZE, (0, 0), 2)
        try:
            P.plan_end(tris, "rear", host, 0.40, 0.0, 0.6)
        except ValueError as error:
            assert "wings/exhausts" in str(error) or "unbacked" in str(error), error
        else:
            raise AssertionError(f"mounted plate on {name}")


def test_fallback_drops_majority_unbacked_open_bay_but_keeps_bracket_over_slot():
    # #277: an open-diffuser prototype with only a narrow 4 cm lip (70% open void > OPENING
    # behind the plate, cls=0 bay) drops its fallback plate (>= UNBACKED_DROP = 50% unbacked).
    open_bay = rear_quad(-0.4, 0.4, 0.38, 0.42, -2.00, name="trunk") + rear_quad(
        -0.4, 0.4, 0.0, 0.8, -1.60, cls=0, name="body"
    )
    host = P.HostPlate("rear", (0.0, 0.40, -2.0), SIZE, (0, 0), 2)
    try:
        P.plan_end(open_bay, "rear", host, 0.40, 0.0, 0.6)
    except ValueError as error:
        assert "unbacked" in str(error), error
    else:
        raise AssertionError("kept a 70%-unbacked floating plate")

    # Control: a road-car bumper bar backing 75% of the plate over a lower intake slot
    # (25% opening, < UNBACKED_DROP; e.g. HON_CRXsi_91 / SUB_LegacyRS_90) stays mounted.
    bumper_bar = quad(-0.5, 0.5, 0.34, 0.45, 2.00, name="bumperFa") + quad(
        -0.5, 0.5, 0.15, 0.34, 1.82, cls=0, name="bumperFa"
    )
    front_host = P.HostPlate("front", (0.0, 0.38, 2.0), SIZE, (0, 0), 2)
    plate = P.plan_end(bumper_bar, "front", front_host, 0.38, 0.0, 0.6)
    assert plate.source == "host" and plate.surface == "bumperFa", plate


def test_body_triangles_marks_wing_and_exhaust_preserving_lamps():
    from types import SimpleNamespace

    from dsfforza.formats import carbin

    def make_sec(name, material):
        pts = [(0.0, 0.5, 2.0), (0.2, 0.5, 2.0), (0.1, 0.7, 2.0)]
        verts = [carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0), b"\x00\x00\x00\x00") for p in pts]
        sub = carbin.SubSection(material, 1, 4, (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0), [0, 1, 2])
        return carbin.Section(name, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), verts, verts, [sub], 3)

    place = SimpleNamespace(dy=0.0, dz=0.0, point=lambda p: (-p[0], p[1], -p[2]))
    secs = [
        make_sec("winga", "body"),
        make_sec("spoilera", "plastic2"),
        make_sec("winga", "tail_light"),
        make_sec("exhausta", "chrome"),
        make_sec("bumperRa", "body"),
    ]
    feats = [f for _, _, _, f in P.body_triangles(secs, 1, place)]
    arr_feats = P._body_triangles_arrays(secs, 1, place)[3].tolist()
    expected = [P.FEAT_WING, P.FEAT_WING, P.FEAT_LAMP, P.FEAT_EXHAUST, 0]
    assert feats == expected and arr_feats == expected, (feats, arr_feats)


def test_fallback_does_not_clip_below_ground_or_off_bottom_of_depth_map():
    # #878: a flat 2 cm splitter lip at y_gnd 5..7 cm below an intake and curved nose
    # (AUD_2_R8_06 / RAD_SR8LM_10) must not beat the nose by sliding off the bottom of
    # dm and clipping below ground.
    tris = (
        quad(-0.5, 0.5, 0.04, 0.07, 2.05, name="bumperFa")  # flat front splitter lip
        + quad(-0.5, 0.5, 0.07, 0.17, 1.85, cls=2, name="bumperFa", feat=P.FEAT_GRILLE)
        + curved_bumper(1.5, y0=0.17, y1=0.45, z=2.02)
    )
    host = P.HostPlate("front", (0.0, 0.25, 2.0), SIZE, (0, 0), 2)
    plate = P.plan_end(tris, "front", host, 0.25, 0.0, 0.6)
    assert plate.source == "host", plate
    assert plate.centre[1] - plate.size[1] / 2 >= 0.05, plate
    assert plate.centre[1] > 0.17, plate


def test_fallback_does_not_slide_off_top_of_depth_map():
    # Mirror of #878 at the top edge of dm: a 2 cm strip at y 0.98..1.00 (top of dm)
    # must not beat a sloped panel below by clamping r0 to 0.
    tris = quad(-0.5, 0.5, 0.98, 1.00, 2.05, name="body") + slope(-0.5, 0.5, 0.60, 0.98, 2.00, 1.80, name="body")
    dm = P.depth_map(tris, "front", (-0.6, 0.6), (0.0, 1.0))
    y, size, _ = P.fallback_height(dm, 0.90, SIZE, ground=0.0)
    assert y + size[1] / 2 <= 1.0 + 1e-9, (y, size)


def test_fallback_respects_explicit_ground_above_dm_bottom():
    # Even when dm extends below ground, fallback_height keeps the plate bottom >= ground.
    tris = quad(-0.5, 0.5, -0.05, 0.03, 2.05, name="bumperFa") + slope(
        -0.5, 0.5, 0.03, 0.40, 2.00, 1.85, name="bumperFa"
    )
    dm = P.depth_map(tris, "front", (-0.6, 0.6), (-0.10, 1.0))
    y, size, _ = P.fallback_height(dm, 0.15, SIZE, ground=0.05)
    assert y - size[1] / 2 >= 0.05 - 1e-9, (y, size)


def test_rest_fallback_counts_out_of_bounds_plate_cells_as_unbacked():
    # If a plate hangs off the bottom of dm so only 2 of 12 rows remain in bounds,
    # _rest_fallback must count the missing rows as unbacked (>= UNBACKED_DROP).
    tris = quad(-0.5, 0.5, 0.05, 0.07, 2.05, name="bumperFa")
    dm = P.depth_map(tris, "front", (-0.6, 0.6), (0.05, 1.60))
    rows = slice(dm.depth.shape[0] - 2, dm.depth.shape[0])
    cols = slice(int(round(dm.col(-SIZE[0] / 2))), int(round(dm.col(SIZE[0] / 2))) + 1)
    ok = np.isfinite(dm.depth[rows, cols])
    try:
        P._rest_fallback(dm, rows, cols, (0.0, 0.01), SIZE, ok)
    except ValueError as error:
        assert "unbacked" in str(error), error
    else:
        raise AssertionError("accepted a plate hanging 83% off the bottom of dm")


def _wall_ray(*rises_mm):
    # One row seen from the rear, with the floor at depth zero in column 0.
    depth = -np.array([[0, *rises_mm]], dtype=float) / 1000
    paint = np.full(depth.shape, P.CLASS["paint"])
    zeros = np.zeros(depth.shape, dtype=int)
    dm = P.DepthMap("rear", 0.0, 0.0, depth, paint, zeros, ["body"], zeros)
    return P.pocket_ray(dm, (0, 0), (0, 1), len(rises_mm), 0.0)


def test_pocket_ray_stops_at_first_crest():
    # CHE_CorvetteZR1_70: the dip after the first ridge is smaller than POCKET_GAP.
    assert _wall_ray(5, 44, 30, 30, 30, 38, 79, 99, 107) == (1, "wall", 0.044)


def test_pocket_ray_follows_a_long_wall_to_the_map_edge():
    assert _wall_ray(*range(5, 61, 5)) == (1, "wall", 0.060)


def test_pocket_ray_follows_a_rise_beyond_a_plateau():
    assert _wall_ray(5, 10, 10, 10, 25, 20) == (1, "wall", 0.025)


def test_pocket_ray_ends_the_wall_at_missing_surface():
    for missing in (np.inf, -np.inf, np.nan):
        assert _wall_ray(5, 10, missing, 50) == (1, "wall", 0.010)


def test_pocket_ray_sees_trim_art_lower_wall_and_gap():
    # #527 (LAM_Gallardo_05): varying-texel trim (dsf_trim_art -> cls=textured, feat=0)
    # protruding 3.4 cm below the yellow bumper recess is a real lower wall, not a flat
    # decal to skip past.
    floor = rear_quad(-0.35, 0.35, 0.25, 0.38, -1.94, cls=1, name="bumperRa")
    upper_and_sides = (
        rear_quad(-0.8, 0.8, 0.38, 0.60, -2.01, cls=1, name="bumperRa")
        + rear_quad(-0.8, -0.35, 0.25, 0.38, -1.98, cls=1, name="bumperRa")
        + rear_quad(0.35, 0.8, 0.25, 0.38, -1.98, cls=1, name="bumperRa")
    )
    lower_trim_wall = rear_quad(-0.8, 0.8, 0.12, 0.25, -1.974, cls=P.CLASS["textured"], name="body", feat=0)
    host = P.HostPlate("rear", (0.0, 0.32, -2.0), SIZE, (0, 0), 2)
    plate = P.plan_end(floor + upper_and_sides + lower_trim_wall, "rear", host, 0.32, 0.0, 0.9)
    assert plate.source == "pocket" and plate.surface == "bumperRa", plate
    assert abs(plate.centre[1] - 0.315) < 0.015, plate
    assert abs(plate.depth - (-1.94 - P.PROUD)) < 0.005, plate

    # #527 (TES_RoadsterS_11): a 4 cm recessed dsf_trim_art diffuser below the bumper
    # pocket is a real lower gap, so the pocket is found instead of walking off the car.
    lower_trim_gap = rear_quad(-0.8, 0.8, 0.05, 0.25, -1.90, cls=P.CLASS["textured"], name="body", feat=0)
    plate_gap = P.plan_end(floor + upper_and_sides + lower_trim_gap, "rear", host, 0.32, 0.0, 0.9)
    assert plate_gap.source == "pocket" and plate_gap.surface == "bumperRa", plate_gap
    assert abs(plate_gap.centre[1] - 0.315) < 0.015, plate_gap


def test_pocket_off_centre_derived_from_vanilla_min_width():
    assert abs(P.POCKET_OFF_CENTRE - P.VANILLA_MIN_PLATE[0] / 2) < 1e-12


def test_vanilla_plate_ground_rejects_low_diffuser_pocket_and_low_nose_window():
    # #527: a low rear diffuser slot (y_gnd = 0.15 m, min-plate bottom 0.0995 m < 0.1186 m,
    # TOY_6_Supra_05) is rejected by VANILLA_PLATE_GROUND, while a valid pocket above stays.
    low_diffuser = rear_quad(-0.35, 0.35, 0.10, 0.20, -1.95, cls=2, name="body") + framed(
        -0.35, 0.35, 0.10, 0.20, -2.02, outer=(-0.8, 0.8, 0.06, 0.30), name="body"
    )
    dm_rear = P.depth_map(low_diffuser, "rear", (-0.9, 0.9), (0.05, 1.60))
    assert P.pockets(dm_rear, 0.0) == []

    # Low front nose lip at y_gnd = 0.145 m (plate bottom 0.085 m < 0.1186 m,
    # SHE_CobraDaytona_65) is rejected by window_search's VANILLA_PLATE_GROUND check.
    low_nose = quad(-0.5, 0.5, 0.07, 0.22, 2.0)
    dm_front = P.depth_map(low_nose, "front", (-0.6, 0.6), (0.05, 1.60))
    assert P.window_search(dm_front, SIZE, 0.15, 0.0, P.FACE_DOWN) is None


# --- FH4 CarScene Plate locators & plate-lamp wiring --------------------------------------


def _forza_plate_slab(
    *,
    width: float,
    height: float,
    z_forza: float,
    y_centre: float = 0.40,
    x_centre: float = 0.0,
    tilt_dsf: float = 0.0,
    bend: float = 0.0,
    thickness: float = 0.010,
    front: bool = False,
    bone: str = "root",
):
    """Build a synthetic Forza-space 3D PlateLocator slab matching FH4 US/EU_Plate_base."""
    from dsfforza.convert.forza2dsf.car import PlateLocator

    # Rear outward is +z_forza (DSF -z); front outward is -z_forza (DSF +z).
    # In view_coords (place dy=0, dz=0):
    #   rear:  d = -z_forza, so d = d0 + tilt*dy + bend*|ds| => z_forza = z0 - tilt*dy - bend*|dx|
    #   front: d = +z_forza, so d = d0 + tilt*dy + bend*|ds| => z_forza = z0 + tilt*dy + bend*|dx|
    out_z = -1.0 if front else 1.0
    xs = np.linspace(-width / 2, width / 2, 13)
    ys = np.linspace(-height / 2, height / 2, 7)
    pts = []
    nrms = []
    for face_sign, off in ((1.0, 0.0), (-1.0, -thickness * out_z)):
        for dx in xs:
            for dy in ys:
                dz_plane = (-out_z) * (tilt_dsf * dy + bend * abs(dx))
                pts.append((x_centre + dx, y_centre + dy, z_forza + dz_plane + off))
                ny = tilt_dsf * face_sign
                nz = out_z * face_sign
                inv = 1.0 / np.hypot(ny, nz)
                nrms.append((0.0, ny * inv, nz * inv))
    return PlateLocator(np.array(pts, dtype=np.float64), np.array(nrms, dtype=np.float64), bone)


def _body_section(name: str, z_forza: float, *, x0=-0.6, x1=0.6, y0=0.1, y1=0.9, material="body"):
    """Minimal Forza-space LOD-1 carbin.Section quad at z = z_forza."""
    from dsfforza.formats import carbin

    pts = [(x0, y0, z_forza), (x1, y0, z_forza), (x1, y1, z_forza), (x0, y1, z_forza)]
    verts = [carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0), b"\x00\x00\x00\x00") for p in pts]
    sub = carbin.SubSection(material, 1, 4, (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0), [0, 1, 2, 0, 2, 3])
    return carbin.Section(name, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), verts, verts, [sub], 3)


def _step_bumper(material, *, seam=None):
    """A moulded recess open above. The left and right halves have slightly different slopes."""
    from types import SimpleNamespace

    from dsfforza.formats import carbin

    body = _body_section("winga", 2.0, material=material)
    pool = body.lod_vertices
    pool.clear()
    sub = body.subsections[0]
    sub.indices = []

    def panel(name, points):
        start = len(pool)
        for x, y, z in points:
            uv = (x + (1 if name == seam else 0), y)
            pool.append(carbin.Vertex((x, y, z), uv, (0.0, 0.0), (0.0, 0.0, 1.0)))
        sub.indices.extend(start + k for k in (0, 1, 2, 0, 2, 3))

    a, b = (-0.21, 0.64, 2.0), (0.21, 0.64, 2.0)
    c, d = (0.21, 0.8, 2.0), (-0.21, 0.8, 2.003)
    panel("floor", (a, b, c, d))
    panel("left", (a, d, (-0.25, 0.8, 2.14), (-0.25, 0.64, 2.14)))
    panel("right", (b, c, (0.25, 0.8, 2.14), (0.25, 0.64, 2.14)))
    panel("bottom", (a, b, (0.21, 0.6, 2.14), (-0.21, 0.6, 2.14)))
    pack = P._body_triangles_arrays([_body_section("bumperFa", -2.0), body], 1, SimpleNamespace(dy=0.0, dz=0.0))
    return P._body_tris_slice(pack, np.arange(len(pack[0])) >= 2)


def test_moulded_trim_pocket_survives_a_change_of_finish():
    from unittest.mock import patch

    def plan(material):
        return P.plan_end(_step_bumper(material), "rear", P.standard_plates().plates["rear"], 0.94, 0.0, 0.9)

    plain = plan("dsf_trim_grey~plastic2")
    assert plain.source == "pocket" and plain.surface == "winga"
    assert plan("dsf_trim_art~plastic2") == plain
    with patch("dsfforza._accel.plates_depth_map", return_value=None):
        assert plan("dsf_trim_art~plastic2") == plain


def test_textured_pocket_requires_source_trim_continuous_onto_every_wall():
    for tris in (
        _step_bumper("dsf_trim_art"),
        _step_bumper("dsf_trim_art~numplate"),
        _step_bumper("dsf_trim_art~plastic2", seam="left"),
        _step_bumper("dsf_trim_art~plastic2", seam="right"),
        _step_bumper("dsf_trim_art~plastic2", seam="bottom"),
    ):
        dm = P.depth_map(tris, "rear", (-0.9, 0.9), (0.05, 1.6))
        assert not P.pockets(dm, 0.0)


def _trim_map(*bands, separate=False, end="rear"):
    """Horizontal bands (bottom, top, Forza z), each with its own UV chart."""
    from types import SimpleNamespace

    from dsfforza.formats import carbin

    body = _body_section("bumperRa", 2.0, material="dsf_trim_art@0.25~misc")
    pool = body.lod_vertices
    pool.clear()
    sub = body.subsections[0]
    sub.indices = []
    for i, (bottom, top, z) in enumerate(bands):
        start = len(pool)
        for x, y in [(-0.5, bottom), (0.5, bottom), (0.5, top), (-0.5, top)]:
            pool.append(carbin.Vertex((x, y, z), (float(i), y), (0.0, 0.0), (0.0, 0.0, 1.0)))
        if separate and i:
            sub = carbin.SubSection(sub.material, 1, 4, sub.uv_transform, [])
            body.subsections.append(sub)
        sub.indices.extend(start + k for k in (0, 1, 2, 0, 2, 3))
    # Slice off an unrelated section as plan() does when splitting the ends.
    pack = P._body_triangles_arrays([_body_section("bumperFa", -2.0), body], 1, SimpleNamespace(dy=0.0, dz=0.0))
    return P.depth_map(P._body_tris_slice(pack, np.arange(len(pack[0])) >= 2), end, (-0.6, 0.6), (0.0, 0.8))


def test_rear_fallback_avoids_backed_trim_overlay():
    from dataclasses import replace

    dm = _trim_map((0.0, 0.8, 2.0), (0.34, 0.39, 2.001))
    r, c = P._in_bounds_window(dm, (0.0, 0.4), SIZE, 0.0)
    assert not dm.feat.any()
    assert np.unique(dm.sec[r, c]).size == np.unique(dm.cls[r, c]).size == 1
    assert np.isclose(dm.art.mixed(dm, r, c), 5 / dm.depth[r, c].shape[0])
    # Without the chart distinction the prior wins. The same plate fits above the strip.
    assert np.isclose(P.fallback_height(replace(dm, art=None), 0.4, SIZE)[0], 0.4)
    y, size, _ = P.fallback_height(dm, 0.4, SIZE)
    assert size == SIZE and y - size[1] / 2 >= 0.39


def test_rear_fallback_ignores_coplanar_uv_seam_and_incomplete_backing():
    for bands in (
        ((0.0, 0.4, 2.0), (0.4, 0.8, 2.0)),  # UV seam at shared positions
        ((0.34, 0.39, 0.0), (0.0, 0.8, 0.0)),  # earlier chart wins exact depth ties
        ((0.0, 0.41, 2.0), (0.4, 0.8, 2.001)),  # one row of overlap
    ):
        dm = _trim_map(*bands)
        r, c = P._in_bounds_window(dm, (0.0, 0.4), SIZE, 0.0)
        assert dm.art.mixed(dm, r, c) == 0.0
        assert len(dm.art.depths) == 2
        assert np.isclose(P.fallback_height(dm, 0.4, SIZE)[0], 0.4)


def test_trim_overlay_needs_one_subsection_and_one_backing_for_all_charts():
    base = (0.0, 0.8, 2.0)
    strips = ((0.35, 0.37, 2.001), (0.42, 0.44, 2.001))
    dm = _trim_map(base, *strips)
    r, c = P._in_bounds_window(dm, (0.0, 0.4), SIZE, 0.0)
    assert np.isclose(dm.art.mixed(dm, r, c), 4 / dm.depth[r, c].shape[0])
    for other in (
        _trim_map(base, *strips, separate=True),
        _trim_map((0.0, 0.4, 2.0), (0.4, 0.8, 2.0), *strips),
    ):
        assert other.art.mixed(other, r, c) == 0.0
    assert _trim_map(base, *strips, end="front").art is None


def test_trim_overlay_depth_rasterizer_parity():
    from unittest.mock import patch

    bands = ((0.34, 0.39, 2.001), (0.0, 0.8, 2.0))
    dm = _trim_map(*bands)
    selected = P.fallback_height(dm, 0.4, SIZE)
    with patch("dsfforza._accel.plates_depth_map", return_value=None):
        software = _trim_map(*bands)
        assert P.fallback_height(software, 0.4, SIZE) == selected
    _same_depth_map(dm, software)
    np.testing.assert_array_equal(dm.art.winner, software.art.winner)
    assert dm.art.depths.keys() == software.art.depths.keys()
    for key, depth in dm.art.depths.items():
        np.testing.assert_array_equal(depth, software.art.depths[key])


def test_trim_overlay_skips_incomplete_or_already_mixed_windows():
    for missing in (True, False):
        dm = _trim_map((0.0, 0.8, 2.0), (0.34, 0.39, 2.001))
        # Every candidate straddles the centre column.
        col = round(dm.col(0.0))
        if missing:
            dm.depth[:, col] = np.inf
        else:
            dm.cls[:, col] = P.CLASS["paint"]
        P.fallback_height(dm, 0.4, SIZE)
        assert not dm.art.charts


def test_fh4_locator_us_slab_keeps_size_and_snaps_to_body():
    # US 305 x 152 mm slab (aspect 2.00:1) standing 15 mm proud of a flat rear bumper
    # (10 mm slab thickness + 5 mm mounting offset): keeps US dimensions and snaps flush
    # to the LOD-1 bumper at min(body_d) - PROUD with bumperRa panel ownership.
    from types import SimpleNamespace

    place = SimpleNamespace(dy=0.0, dz=0.0, point=lambda p: (-p[0], p[1], -p[2]))
    body_rear = rear_quad(-0.6, 0.6, 0.1, 0.8, -2.000, cls=1, name="bumperRa")
    # Locator front face at z_forza = 2.015 (DSF z = -2.015), back face at z_forza = 2.005 (DSF z = -2.005)
    loc = _forza_plate_slab(width=0.305, height=0.152, z_forza=2.015, y_centre=0.35, tilt_dsf=0.10, thickness=0.010)
    sl = P._scene_locator([loc], "rear", place, z_mid=0.0)
    assert sl is not None
    host = P.HostPlate("rear", (0.0, 0.45, -2.0), SIZE, (0, 0), 2)
    plate = P.plan_end(body_rear, "rear", host, 0.45, 0.0, 0.9, scene_locator=sl)
    assert plate.source == "forza-locator" and plate.surface == "bumperRa", plate
    assert abs(plate.size[0] - 0.305) < 1e-3 and abs(plate.size[1] - 0.152) < 1e-3, plate
    assert abs(plate.centre[1] - 0.35) < 1e-3 and abs(plate.tilt - 0.10) < 0.01, plate
    assert plate.bend == 0.0, plate
    # Snapped to the bumper at d = -2.000 (not floating at -2.015) with tilt clearance.
    expected_d = -2.000 - 0.10 * (0.152 / 2) - P.PROUD
    assert abs(plate.depth - expected_d) < 0.003, (plate.depth, expected_d)


def test_fh4_locator_eu_wide_slab_preserves_host_aspect_inside_recess_height():
    # EU 520 x 110 mm slab (aspect 4.73:1) on a 0.26 x 0.12 m host: scales host.size by
    # k = min(1.0, 0.52/0.26, 0.11/0.12) = 0.9167 -> 0.2383 x 0.110 m, avoiding 2.5x stretch.
    from types import SimpleNamespace

    place = SimpleNamespace(dy=0.0, dz=0.0, point=lambda p: (-p[0], p[1], -p[2]))
    body_rear = rear_quad(-0.6, 0.6, 0.1, 0.8, -2.200, cls=1, name="bumperRa")
    loc = _forza_plate_slab(width=0.520, height=0.110, z_forza=2.203, y_centre=0.43, tilt_dsf=0.0, thickness=0.002)
    sl = P._scene_locator([loc], "rear", place, z_mid=0.0)
    host = P.HostPlate("rear", (0.0, 0.50, -2.2), SIZE, (0, 0), 2)
    plate = P.plan_end(body_rear, "rear", host, 0.50, 0.0, 0.9, scene_locator=sl)
    assert plate.source == "forza-locator" and plate.surface == "bumperRa", plate
    k = 0.110 / SIZE[1]
    assert abs(plate.size[0] - SIZE[0] * k) < 1e-3 and abs(plate.size[1] - 0.110) < 1e-3, plate
    assert abs((plate.size[0] / plate.size[1]) - (SIZE[0] / SIZE[1])) < 1e-3, plate
    assert abs(plate.depth - (-2.200 - P.PROUD)) < 0.002, plate


def test_fh4_locator_curved_eu_slab_recovers_tilt_and_clamped_bend():
    # Curved EU slab (like AST_One77_10 / TVR_Sagaris_05) recovers tilt and convex bend,
    # clamped to [0, BEND_MAX].
    from types import SimpleNamespace

    place = SimpleNamespace(dy=0.0, dz=0.0, point=lambda p: (-p[0], p[1], -p[2]))
    body_rear = rear_quad(-0.6, 0.6, 0.1, 0.8, -2.250, cls=1, name="body")
    loc = _forza_plate_slab(
        width=0.518, height=0.110, z_forza=2.270, y_centre=0.44, tilt_dsf=0.28, bend=0.09, thickness=0.002
    )
    sl = P._scene_locator([loc], "rear", place, z_mid=0.0)
    host = P.HostPlate("rear", (0.0, 0.44, -2.25), SIZE, (0, 0), 2)
    plate = P.plan_end(body_rear, "rear", host, 0.44, 0.0, 0.9, scene_locator=sl)
    assert plate.source == "forza-locator" and abs(plate.tilt - 0.28) < 0.01, plate
    assert abs(plate.bend - 0.09) < 0.01, plate

    # Extreme curvature is clamped to BEND_MAX.
    steep = _forza_plate_slab(width=0.518, height=0.110, z_forza=2.270, y_centre=0.44, bend=0.40, thickness=0.002)
    sl_steep = P._scene_locator([steep], "rear", place, z_mid=0.0)
    plate_steep = P.plan_end(body_rear, "rear", host, 0.44, 0.0, 0.9, scene_locator=sl_steep)
    assert abs(plate_steep.bend - P.BEND_MAX) < 1e-6, plate_steep


def test_fh4_locator_unbacked_falls_back_to_locator_plane_and_bone_section():
    # Open-frame rear (like AC_Class10_15: chassis 0.35 m behind plate, > OPENING) keeps
    # the locator's rear plane and maps bone names to damage panel sections.
    from types import SimpleNamespace

    place = SimpleNamespace(dy=0.0, dz=0.0, point=lambda p: (-p[0], p[1], -p[2]))
    far_body = rear_quad(-0.6, 0.6, 0.1, 0.8, -2.15, cls=1, name="body")
    for bone, expected_sec in (
        ("boneTrunk", "trunk"),
        ("boneTrunk_license", "trunk"),
        ("trunkSlaveTop", "trunk"),
        ("BumperR_002", "bumperRa"),
        ("boneBumperF_license", "bumperFa"),
        ("root", "body"),
    ):
        loc = _forza_plate_slab(width=0.305, height=0.152, z_forza=2.530, y_centre=0.30, thickness=0.010, bone=bone)
        sl = P._scene_locator([loc], "rear", place, z_mid=0.0)
        host = P.HostPlate("rear", (0.0, 0.30, -2.5), SIZE, (0, 0), 2)
        plate = P.plan_end(far_body, "rear", host, 0.30, 0.0, 0.9, scene_locator=sl)
        assert plate.source == "forza-locator" and plate.surface == expected_sec, (bone, plate)
        # Back face is at z_forza = 2.520 (DSF d = -2.520), minus PROUD.
        assert abs(plate.depth - (-2.520 - P.PROUD)) < 0.002, (bone, plate.depth)


def test_fh4_locator_end_classification_and_zero_leak():
    # Geometry centroid classifies front vs rear (never filename), both ends work on
    # AST_DB5Bond_64-style cars, and plateless hosts / no-plate calls leak zero geometry.
    from pathlib import Path
    from types import SimpleNamespace

    from dsfforza.convert.forza2dsf.car import ForzaCar, SceneInputs

    place = SimpleNamespace(dy=0.0, dz=0.0, point=lambda p: (-p[0], p[1], -p[2]))
    rear_loc = _forza_plate_slab(width=0.520, height=0.110, z_forza=2.11, y_centre=0.40, front=False, bone="boneTrunk")
    front_loc = _forza_plate_slab(
        width=0.520, height=0.110, z_forza=-2.31, y_centre=0.20, front=True, bone="boneBumperF_license"
    )
    body = [_body_section("trunk", 2.10), _body_section("bumperFa", -2.30)]
    scene = SceneInputs([], {}, [], plate_locators=(rear_loc, front_loc))
    car = ForzaCar("TEST", Path(), body, body, [], scene=scene)

    # Plateless host: zero plate sections added, original body untouched.
    no_host = P.HostPlates({}, (0.0, 1.0))
    out_none, pp_none = P.apply(car, place, 0.0, no_host, log=lambda *_: None)
    assert pp_none.plates == [] and len(out_none) == len(body)
    assert all(P.SECTION_SUFFIX not in s.name for s in out_none)

    # Host with both ends: both front and rear resolve via forza-locator to their own panels.
    both_host = P.HostPlates(
        {
            "rear": P.HostPlate("rear", (0.0, 0.40, -2.1), SIZE, (0, 0), 2),
            "front": P.HostPlate("front", (0.0, 0.20, 2.3), SIZE, (0, 0), 2),
        },
        (0.0, 1.0),
    )
    out_both, pp_both = P.apply(car, place, 0.0, both_host, log=lambda *_: None)
    by_end = {p.end: p for p in pp_both.plates}
    assert set(by_end) == {"rear", "front"}
    assert by_end["rear"].source == "forza-locator" and by_end["rear"].surface == "trunk"
    assert by_end["front"].source == "forza-locator" and by_end["front"].surface == "bumperFa"
    assert len(out_both) == len(body) + 2


def test_fh4_rake_pitch_transforms_plate_locators_like_body():
    import math

    from dsfforza.convert import fh4

    loc = _forza_plate_slab(width=0.305, height=0.152, z_forza=2.20, y_centre=0.35, tilt_dsf=0.15)
    orig_pts = loc.positions.copy()
    orig_nrm = loc.normals.copy()
    locs = [loc]
    y_pivot, mid_z, theta = 0.25, -0.10, 0.04
    fh4._apply_rake_pitch([], [], [], {}, {}, y_pivot, mid_z, theta, plate_locators=locs)
    c, s = math.cos(theta), math.sin(theta)
    expected_pts = np.array([fh4._pitch_point(tuple(p), y_pivot, mid_z, c, s) for p in orig_pts])
    expected_nrm = np.array([fh4._pitch_vector(tuple(n), c, s) for n in orig_nrm])
    assert np.allclose(locs[0].positions, expected_pts, atol=1e-12)
    assert np.allclose(locs[0].normals, expected_nrm, atol=1e-12)


def test_fh4_plate_base_material_filter_and_numplate_lamp_wiring():
    from types import SimpleNamespace

    from dsfforza.convert import fh4
    from dsfforza.convert import forza_materials as fm

    def fake_mat(name, shader):
        return SimpleNamespace(name=name, params=SimpleNamespace(shader_name=shader))

    assert fh4._is_plate_base_material(fake_mat("US_Plate_base", "retro_licenseplate_base"))
    assert fh4._is_plate_base_material(fake_mat("EU_Plate_base", "retro_licenseplate_base"))
    assert fh4._is_plate_base_material(fake_mat("EU_Plate_base", "badge_clc_diffusemetallerpch1masknorm"))
    assert fh4._is_plate_base_material(fake_mat("US_Plate_base|0", "badge_clc_diffusemetallerpch1masknorm"))
    for bad in (
        ("US_Plate_Atlas", "retro_licenseplate_atlas"),
        ("EU_Plate_Atlas", "licenseplate_atlas"),
        ("EU_Plate_Shadow", "licenseplate_shadow"),
        ("Screw", "ch1diffnormglossalphaemissive"),
        ("Plate_Light", "gls_ch1glossopacityemissive"),
        ("blkPlastic_SGL", "ch2diffnormglossalphaemissive"),
        ("frame", "simplediffuse"),
    ):
        assert not fh4._is_plate_base_material(fake_mat(*bad)), bad

    # dsf_trim_art~numplate preserves dsf_trim_art material rendering while activating plates.py lamps.
    tech = "dsf_trim_art~numplate"
    assert fm.technique_scale(tech) == ("dsf_trim_art", 1.0)
    assert fm.technique_source(tech) == "numplate"
    assert fm.classify(tech) == (fm.TEXTURED, fm.NODAMAGE)
    place = SimpleNamespace(dy=0.0, dz=0.0, point=lambda p: (-p[0], p[1], -p[2]))
    lamp_sec = _lamp_section([[(-0.15, 0.5, 2.0), (0.15, 0.5, 2.0), (0.0, 0.5, 1.95)]], (0.0, -1.0, 0.0))
    lamp_sec.subsections[0].material = tech
    assert len(P.plate_lamps([lamp_sec], "rear", place, 0.0)) == 1
    assert P.lamp_aim([lamp_sec], "rear", place, 0.0) == "down"


def test_fallback_excludes_unbacked_chin_overhang_from_mixed():
    # #1297 (fm4/CHE_CamaroZ28_70): a shallow chin valance (9 cm tall for a 12 cm plate)
    # over recessed same-section underbody (> OPENING = 10 cm behind, < 30 cm face_cells)
    # must not score mixed = 0.0 for unbacked air; the fully backed height above wins.
    chin_and_underbody = (
        quad(-0.5, 0.5, 0.14, 0.19, 1.84, cls=1, name="bumperFa")  # 16 cm behind chin (> OPENING)
        + quad(-0.5, 0.5, 0.19, 0.28, 2.00, cls=1, name="bumperFa")  # 9 cm shallow chin valance
        + quad(-0.5, 0.5, 0.28, 0.35, 1.93, cls=2, name="bumperFa", feat=P.FEAT_GRILLE)  # backed grille
        + quad(-0.5, 0.5, 0.35, 0.42, 1.96, cls=1, name="bumperFa")  # backed bumper bar
        + quad(-0.5, 0.5, 0.42, 0.49, 1.93, cls=2, name="hooda")
    )
    dm = front_map(chin_and_underbody)
    # On the overhanging chin itself (y = 0.22, spanning 0.166..0.274 at 0.9x), unbacked
    # cells inside _plate_cells are excluded from ok_backed instead of rewarded with mixed = 0.0.
    shrunk = (SIZE[0] * 0.9, SIZE[1] * 0.9)
    r, c_ = P._in_bounds_window(dm, (0.0, 0.22), shrunk, 0.14)
    ok = P.face_cells(dm)[r, c_]
    tilt, bend, nearest, _ = P.rest(dm, r, c_, (0.0, 0.22), ok)
    ok_backed = P._backed_window_mask(dm, r, c_, 0.22, shrunk, ok, tilt, bend, nearest)
    assert ok_backed.shape == ok.shape
    assert 0 < int(ok_backed.sum()) < int(ok.sum())
    # Fallback search skips the overhanging chin (which won at y = 0.22 before #1297) and
    # picks the fully backed height above it.
    y, size, _ = P.fallback_height(dm, 0.22, SIZE, ground=0.14)
    assert y > 0.23, (y, size)
    r_win, c_win = P._plate_cells(dm, (0.0, y), size)
    assert float(dm.depth[r_win, c_win].max()) <= -1.92, dm.depth[r_win, c_win].max()


def test_fallback_mixed_is_one_when_ok_backed_is_empty():
    # A protruding non-mount wing/exhaust > OPENING ahead of every face cell inside the
    # plate pushes the rested plane out so ok_backed is empty; mixed must be 1.0 without crashing.
    tris = quad(-0.04, 0.04, 0.38, 0.42, 2.16, cls=2, name="winga", feat=P.FEAT_WING) + quad(
        -0.5, 0.5, 0.0, 0.8, 2.00, cls=1, name="bumperFa"
    )
    dm = front_map(tris)
    # Only the non-mount strip sits at z=2.16 while face cells lie 16 cm behind (> OPENING).
    r, c_ = P._in_bounds_window(dm, (0.0, 0.40), SIZE, 0.0)
    ok = P.face_cells(dm)[r, c_]
    # Restrict face cells strictly inside _plate_cells so every ok cell is unbacked.
    pr, pc = P._plate_cells(dm, (0.0, 0.40), SIZE)
    strict_ok = np.zeros_like(ok)
    strict_ok[pr.start - r.start : pr.stop - r.start, pc.start - c_.start : pc.stop - c_.start] = ok[
        pr.start - r.start : pr.stop - r.start, pc.start - c_.start : pc.stop - c_.start
    ]
    non_mount = P._non_mount_mask(dm)[r, c_]
    rest_mask = strict_ok | (np.isfinite(dm.depth[r, c_]) & non_mount)
    tilt, bend, nearest, _ = P.rest(dm, r, c_, (0.0, 0.40), rest_mask)
    ok_backed = P._backed_window_mask(dm, r, c_, 0.40, SIZE, strict_ok, tilt, bend, nearest)
    assert strict_ok.sum() > 6 and not ok_backed.any()

    # End-to-end fallback_height on a single-height window where ok_backed is empty:
    # must not raise ValueError from np.bincount([]).max() and must report 100% mixed.
    dm_only = P.depth_map(
        quad(-0.04, 0.04, 0.39, 0.41, 2.16, cls=2, name="winga", feat=P.FEAT_WING)
        + quad(-0.11, 0.11, 0.36, 0.44, 2.00, cls=1, name="bumperFa"),
        "front",
        (-0.15, 0.15),
        (0.33, 0.47),
    )
    _, _, note = P.fallback_height(dm_only, 0.40, SIZE, ground=0.33)
    assert "100% on other sections" in note, note


def test_fallback_unbacked_mixed_accel_parity():
    from unittest.mock import patch

    tris = (
        quad(-0.5, 0.5, 0.14, 0.19, 1.84, cls=1, name="bumperFa")
        + quad(-0.5, 0.5, 0.19, 0.28, 2.00, cls=1, name="bumperFa")
        + quad(-0.5, 0.5, 0.28, 0.35, 1.93, cls=2, name="bumperFa", feat=P.FEAT_GRILLE)
        + quad(-0.5, 0.5, 0.35, 0.42, 1.96, cls=1, name="bumperFa")
        + quad(-0.5, 0.5, 0.42, 0.49, 1.93, cls=2, name="hooda")
    )
    dm_native = front_map(tris)
    res_native = P.fallback_height(dm_native, 0.22, SIZE, ground=0.14)
    with (
        patch("dsfforza._accel.plates_depth_map", return_value=None),
        patch("dsfforza._accel.plates_rest", return_value=None),
    ):
        dm_sw = front_map(tris)
        res_sw = P.fallback_height(dm_sw, 0.22, SIZE, ground=0.14)
    assert res_native == res_sw


def test_fallback_prefers_solid_bumper_over_recessed_textured_grille():
    # #1367 (fm4/CHR_300_12): a 10 cm painted bumper bar (y=0.40..0.50) edged with 1 cm
    # trim bevels below a tall flat recessed textured upper grille (cls=4, y=0.52..0.76,
    # 5.5 cm deeper). The textured grille is not a solid mounting surface, so fallback
    # places the plate on the painted bumper bar rather than jumping up onto the grille.
    chr300_like = (
        quad(-0.5, 0.5, 0.22, 0.29, 2.00, cls=1, name="bumperFa")  # lower chin
        + quad(-0.5, 0.5, 0.29, 0.39, 1.95, cls=4, name="bumperFa")  # lower intake mesh
        + quad(-0.5, 0.5, 0.39, 0.40, 1.97, cls=2, name="bumperFa")  # lower bevel
        + quad(-0.5, 0.5, 0.40, 0.50, 2.00, cls=1, name="bumperFa")  # 10 cm painted bumper bar
        + quad(-0.5, 0.5, 0.50, 0.51, 1.995, cls=2, name="bumperFa")  # upper trim lip
        + quad(-0.5, 0.5, 0.51, 0.52, 1.95, cls=2, name="bumperFa")  # recessed surround
        + quad(-0.5, 0.5, 0.52, 0.76, 1.945, cls=4, name="bumperFa")  # flat upper grille mesh
        + quad(-0.5, 0.5, 0.76, 0.85, 1.94, cls=1, name="bumperFa")  # nose above grille
    )
    dm = front_map(chr300_like)
    y, size, _ = P.fallback_height(dm, 0.39, SIZE, ground=0.0)
    assert 0.43 <= y <= 0.47, (y, size)


def test_fallback_keeps_grille_when_no_solid_bumper_exists():
    # Single-frame grille cars without a flush solid bumper bar still mount on the grille
    # near the prior rather than jumping onto a steep or recessed edge far away.
    grille_only = quad(-0.5, 0.5, 0.15, 0.65, 2.00, cls=4, name="bumperFa") + quad(
        -0.5, 0.5, 0.65, 0.85, 1.85, cls=1, name="hooda"
    )
    dm = front_map(grille_only)
    y, _, _ = P.fallback_height(dm, 0.38, SIZE, ground=0.0)
    assert abs(y - 0.38) < 0.02, y


def test_window_search_rejects_feat_grille_as_mounting_face():
    # #1367 (fm4/BEN_PMContinental_11): Forza grille1/grille2 techniques classify as
    # TRIM (cls=2) with FEAT_GRILLE. A flat recessed grille must not pass window_search
    # as a mounting recess or flat face, and coplanar walks must stop at FEAT_GRILLE.
    grille_recess = (
        quad(-0.25, 0.25, 0.52, 0.74, 1.95, cls=2, name="bumperFa", feat=P.FEAT_GRILLE)
        + quad(-0.5, 0.5, 0.74, 0.85, 2.00, cls=1, name="bumperFa")
        + quad(-0.5, -0.25, 0.52, 0.74, 2.00, cls=1, name="bumperFa")
        + quad(0.25, 0.5, 0.52, 0.74, 2.00, cls=1, name="bumperFa")
        + quad(-0.5, 0.5, 0.20, 0.52, 2.00, cls=1, name="bumperFa")
    )
    dm = front_map(grille_recess)
    found = P.window_search(dm, SIZE, 0.60, 0.0, P.FACE_DOWN)
    assert found is not None
    source, (_, cy), _, _, _ = found
    assert cy < 0.50 and source == "flat", found
    # Pure grille face with no solid bumper returns None from window_search.
    dm_pure = front_map(quad(-0.5, 0.5, 0.15, 0.75, 2.00, cls=2, name="bumperFa", feat=P.FEAT_GRILLE))
    assert P.window_search(dm_pure, SIZE, 0.40, 0.0, P.FACE_DOWN) is None


def test_fallback_mounting_surface_accel_parity():
    from unittest.mock import patch

    tris = (
        quad(-0.5, 0.5, 0.29, 0.39, 1.95, cls=4, name="bumperFa")
        + quad(-0.5, 0.5, 0.39, 0.40, 1.97, cls=2, name="bumperFa")
        + quad(-0.5, 0.5, 0.40, 0.50, 2.00, cls=1, name="bumperFa")
        + quad(-0.5, 0.5, 0.50, 0.52, 1.96, cls=2, name="bumperFa")
        + quad(-0.5, 0.5, 0.52, 0.76, 1.945, cls=4, name="bumperFa")
    )
    dm_native = front_map(tris)
    res_native = P.fallback_height(dm_native, 0.39, SIZE, ground=0.0)
    with (
        patch("dsfforza._accel.plates_depth_map", return_value=None),
        patch("dsfforza._accel.plates_rest", return_value=None),
    ):
        dm_sw = front_map(tris)
        res_sw = P.fallback_height(dm_sw, 0.39, SIZE, ground=0.0)
    assert res_native == res_sw


def test_fallback_prefers_backed_candidate_over_unbacked_drop():
    # Mirrors FH4 QDA_VTech_77 front / BMW_98_325iFD_89 rear: an upper painted lip with
    # >= UNBACKED_DROP (50%) open air > OPENING behind it must not outrank a backed
    # surface below it at the same face coverage and cause _rest_fallback to drop the plate.
    tris = (
        quad(-0.5, 0.5, 0.25, 0.34, 1.91, cls=4, name="bumperFa")
        + quad(-0.5, 0.5, 0.34, 0.36, 2.00, cls=4, name="bumperFa")
        + quad(-0.5, 0.5, 0.36, 0.45, 1.91, cls=4, name="bumperFa")
        + quad(-0.5, 0.5, 0.45, 0.50, 2.00, cls=1, name="bumperFa")
        + quad(-0.5, 0.5, 0.50, 0.57, 1.80, cls=1, name="bumperFa")
    )
    dm = P.depth_map(tris, "front", (-0.6, 0.6), (0.20, 0.58))
    face = P.face_cells(dm)
    non_mount = P._non_mount_mask(dm)
    # Sanity check: the upper lip at y=0.51 itself fails _rest_fallback (>= UNBACKED_DROP).
    r_hi, c_hi = P._in_bounds_window(dm, (0.0, 0.51), SIZE, 0.20)
    t_hi, b_hi, n_hi, _ = P.rest(dm, r_hi, c_hi, (0.0, 0.51), face[r_hi, c_hi])
    assert P._unbacked_fraction(dm, (0.0, 0.51), SIZE, t_hi, b_hi, n_hi - P.PROUD, face, non_mount) >= P.UNBACKED_DROP
    # fallback_height selects a backed candidate below and _rest_fallback accepts it.
    y, size, _ = P.fallback_height(dm, 0.50, SIZE, ground=0.20)
    rows, cols = P._in_bounds_window(dm, (0.0, y), size, 0.20)
    tilt, bend, depth, _ = P._rest_fallback(dm, rows, cols, (0.0, y), size, np.isfinite(dm.depth[rows, cols]))
    unbacked = P._unbacked_fraction(dm, (0.0, y), size, tilt, bend, depth, face, non_mount)
    assert unbacked < P.UNBACKED_DROP and y <= 0.46, (y, unbacked)


def test_fallback_rear_preserves_uniform_trim_artwork():
    # Mirrors #1284 (fh1/MAS_MC12Corsa_08 rear): a flat, fully backed rear dsf_trim_art
    # panel (cls=4, feat=0) must stay preferred over a narrow, partially unbacked lower
    # painted bumper edge. (Rear depth uses +z, smaller is nearer the rear viewer.)
    rear_tris = (
        quad(-0.5, 0.5, 0.25, 0.34, -1.80, cls=1, name="bumperRa")  # 20 cm recessed underbody (> OPENING)
        + quad(-0.5, 0.5, 0.34, 0.43, -2.00, cls=1, name="bumperRa")  # narrow painted lower bumper lip
        + quad(-0.5, 0.5, 0.43, 0.72, -1.96, cls=4, name="bumperRa")  # flat uniform rear trim panel
    )
    dm = P.depth_map(rear_tris, "rear", (-0.6, 0.6), (-0.1, 1.0))
    y, size, _ = P.fallback_height(dm, 0.46, SIZE, ground=0.20)
    assert y >= 0.49, (y, size)


def test_fallback_front_does_not_trade_backed_grille_for_unbacked_lip():
    # Mirrors FH4 AUD_TTRS_10 front: a front single-frame grille with a thin lower paint
    # chin must not jump onto the chin where ~45% of the plate hangs over unbacked air.
    ttrs_like = (
        quad(-0.5, 0.5, 0.16, 0.24, 1.82, cls=4, name="bumperFa")  # 18 cm deep opening under chin (> OPENING)
        + quad(-0.5, 0.5, 0.24, 0.30, 2.00, cls=1, name="bumperFa")  # 6 cm thin painted splitter lip
        + quad(-0.5, 0.5, 0.30, 0.65, 1.94, cls=4, name="bumperFa")  # single-frame backed grille
    )
    dm = front_map(ttrs_like)
    y, size, _ = P.fallback_height(dm, 0.40, SIZE, ground=0.16)
    rows, cols = P._in_bounds_window(dm, (0.0, y), size, 0.16)
    tilt, bend, depth, _ = P._rest_fallback(dm, rows, cols, (0.0, y), size, np.isfinite(dm.depth[rows, cols]))
    unbacked = P._unbacked_fraction(dm, (0.0, y), size, tilt, bend, depth, P.face_cells(dm), P._non_mount_mask(dm))
    assert y > 0.34 and unbacked < 0.10, (y, unbacked)
