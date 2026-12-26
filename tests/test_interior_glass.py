"""Cockpit glass (glass.InteriorGlass): each converted window takes the cracks and shards
of the vanilla window of its kind that matches it best (#459).

    uv run python tests/test_interior_glass.py     # or every test: uv run python -m tests
"""

from __future__ import annotations

import itertools
import math

from dsfforza.convert import glass

SHARD_UV = ((0.08, 0.20), (0.10, 0.20), (0.09, 0.22))  # shard_bright block
CRACK_UV = ((0.02, 0.20), (0.03, 0.20), (0.03, 0.21))  # crack block
SMEAR_UV = ((0.02, 0.02), (0.05, 0.02), (0.05, 0.05))  # surface block


def _quad(x0, x1, y0, y1, z):
    """A windscreen-like pane facing +z: two triangles."""
    a, b, c, d = (x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)
    return [(a, b, c), (a, c, d)]


def _host_window(s9, width, height, z, overlay):
    tris = [(p, SMEAR_UV, (0.5,) * 3) for p in _quad(-width / 2, width / 2, 0.0, height, z)]
    return glass.HostWindow(s9, tris + overlay, overlay)


def _windscreen(width, height, z, host):
    g = glass.InteriorGlass(host=host)
    for pts in _quad(-width / 2, width / 2, 0.0, height, z):
        g.add("glassF", pts, [(0.0, 0.0, 1.0)] * 3, [0.5] * 3, b"\x00\x05\x00\x01")
    return g


def test_interior_blocks():
    """The strip's 64-texel blocks, as vanilla interiors use them."""
    assert glass.interior_block(SHARD_UV) == "shard_bright"
    assert glass.interior_block(CRACK_UV) == "crack"
    assert glass.interior_block(SMEAR_UV) == "surface"
    assert glass.interior_block(((0.05, 0.08), (0.11, 0.08), (0.08, 0.12))) == "shard_dull"
    assert glass.interior_block(((0.05, 0.02), (0.08, 0.2), (0.06, 0.2))) is None  # straddles


def test_shard_lands_in_the_same_corner_at_the_same_depth():
    """A shard 2 cm inside the host windscreen's top-left corner lands 2 cm inside the
    converted windscreen's top-left corner, with its size, UVs and the window's s9."""
    # host: 1.4 x 0.7 m; shard tip 2 cm from the left edge and 2 cm below the top
    z = 1.0
    shard = ((0.68, 0.68, z), (0.66, 0.68, z), (0.68, 0.66, z))  # +x is the car's left
    host = [_host_window((0, 5), 1.4, 0.7, z, [(shard, SHARD_UV, (0.7, 0.6, 0.5))])]
    g = _windscreen(1.0, 0.5, 1.1, host)
    tris = [(c, r) for c, r in g.triangles() if r != "surface"]
    assert len(tris) == 1
    corners, region = tris[0]
    assert region == "shard_bright"
    pos = [c[0] for c in corners]
    assert [c[1] for c in corners] == list(SHARD_UV)
    assert [c[3] for c in corners] == [0.7, 0.6, 0.5]  # the host's sky terms
    assert all(c[4] == b"\x00\x05\x00\x01" for c in corners)
    # same shape (2 cm legs), in the converted window's top-left corner, on its glass
    assert abs(math.dist(pos[0], pos[1]) - 0.02) < 1e-3
    assert abs(math.dist(pos[0], pos[2]) - 0.02) < 1e-3
    assert all(abs(p[2] - (1.1 - glass.LIFT)) < 1e-6 for p in pos)
    assert abs(pos[0][0] - 0.48) < 0.012 and abs(pos[0][1] - 0.48) < 0.012
    assert g.report["glassf/windscreen"]["host_window"] == [0, 5]


def _side_window(s9, x, z0, z1, overlay, car=None):
    """A vanilla door-like pane at x (facing along x), z0 to z1, 0.3 to 0.7 m high."""
    a, b, c, d = (x, 0.3, z0), (x, 0.3, z1), (x, 0.7, z1), (x, 0.7, z0)
    tris = [((a, b, c), SMEAR_UV, (0.5,) * 3), ((a, c, d), SMEAR_UV, (0.5,) * 3)]
    return glass.HostWindow(s9, tris + overlay, overlay, car=car)


def _add_side(g, section, x, z0, z1):
    for pts in (((x, 0.3, z0), (x, 0.3, z1), (x, 0.7, z1)), ((x, 0.3, z0), (x, 0.7, z1), (x, 0.7, z0))):
        g.add(section, pts, [(1.0 if x > 0 else -1.0, 0.0, 0.0)] * 3, [0.5] * 3, bytes((10, 13, 0, 1)))


def test_each_vanilla_window_goes_to_one_window():
    """Two converted front side windows on the left, one vanilla door: the one it fits
    best takes its cracks, the other keeps its surface only (no vanilla interior carries
    one set on two windows), and a later InteriorGlass sharing the Donors doesn't get it."""
    crack = (((0.8, 0.5, 0.5), (0.8, 0.5, 0.55), (0.8, 0.505, 0.55)), CRACK_UV, (0.5,) * 3)
    donors = glass.Donors(windows=[_side_window((10, 13), 0.8, 0.05, 0.65, [crack], car=7)])
    g = glass.InteriorGlass(host=donors)
    _add_side(g, "doorA", 0.8, 0.05, 0.65)  # the donor's own shape
    _add_side(g, "doorB", 0.8, 0.7, 0.9)
    g.triangles()
    took = {group.split("/")[0]: info.get("host_window") for group, info in g.report.items()}
    assert took == {"doora": [10, 13], "doorb": None}
    assert g.report["doora/side_front/l"]["donor_car"] == 7
    assert g.report["doora/side_front/l"]["donor_rms_mm"] == 0.0
    assert donors.taken == {(7, (10, 13))}
    later = glass.InteriorGlass(host=donors)
    _add_side(later, "doorC", 0.8, 0.05, 0.65)
    assert {r for _, r in later.triangles()} == {"surface"}


def test_the_window_takes_the_set_that_fits_it_best():
    """Two vanilla windscreens, 1.4 x 0.7 m (car 1) and 1.0 x 0.5 m (car 2): a 1.0 x 0.5 m
    converted windscreen takes car 2's set, which the move leaves where it is, whichever
    car the port's host is."""
    z = 1.0
    shard = (((0.48, 0.48, z), (0.46, 0.48, z), (0.48, 0.46, z)), SHARD_UV, (0.5,) * 3)
    big = _host_window((0, 5), 1.4, 0.7, z, [shard])
    small = _host_window((0, 3), 1.0, 0.5, z, [shard])
    big.car, small.car = 1, 2
    g = _windscreen(1.0, 0.5, 1.1, [big, small])
    tris = [corners for corners, r in g.triangles() if r != "surface"]
    assert len(tris) == 1
    info = g.report["glassf/windscreen"]
    assert (info["donor_car"], info["host_window"], info["donor_rms_mm"]) == (2, [0, 3], 0.0)


def test_mismatch_is_how_far_the_set_moves():
    """The RMS move of a set's corners: 0 onto a window of its own shape; onto a window
    2 cm wider on each side, a piece at the left edge moves 2 cm with the rim."""
    z = 1.0
    shard = (((0.70, 0.35, z), (0.69, 0.35, z), (0.70, 0.34, z)), SHARD_UV, (0.5,) * 3)
    d = glass.donor_set(_host_window((0, 5), 1.4, 0.7, z, [shard]))
    same = glass._Rim(_windscreen(1.4, 0.7, z, []).panes()["glassf/windscreen"])
    wider = glass._Rim(_windscreen(1.44, 0.7, z, []).panes()["glassf/windscreen"])
    assert glass.mismatch(d, same) == (0.0, 0.0)
    rms, dropped = glass.mismatch(d, wider)
    assert abs(rms - 0.02) < 0.002 and dropped == 0.0


def test_side_glass_behind_the_eye_takes_none():
    """Side glass wholly behind the driver's eye keeps its surface only, even beside a
    vanilla window of its own shape (vanilla: 2 of 74 such windows have a set); the door
    beside the eye takes one whatever Forza calls it (glassLM on cars with a vent)."""
    crack = (((0.8, 0.5, -0.6), (0.8, 0.5, -0.55), (0.8, 0.505, -0.55)), CRACK_UV, (0.5,) * 3)
    crack2 = (((0.8, 0.5, 0.0), (0.8, 0.5, 0.05), (0.8, 0.505, 0.05)), CRACK_UV, (0.5,) * 3)
    donors = glass.Donors(
        windows=[
            _side_window((10, 13), 0.8, -0.8, -0.45, [crack], car=1),
            _side_window((10, 13), 0.8, -0.3, 0.3, [crack2], car=2),
        ],
        eye_z=-0.1,
    )
    g = glass.InteriorGlass(host=donors)
    _add_side(g, "glassLR", 0.8, -0.8, -0.45)  # behind the eye
    _add_side(g, "glassLM", 0.8, -0.3, 0.3)  # the door, spanning the eye
    g.triangles()
    took = {group.split("/")[0]: info.get("donor_car") for group, info in g.report.items()}
    assert took == {"glasslr": None, "glasslm": 2}


def test_side_glass_behind_the_eye_is_on_its_exterior_slot():
    """Quarter glass behind the driver's eye draws on its window's exterior slot (side
    rear for glassLR), mapped as the exterior glass and filling the slot, on its own
    panel record: its crack bands then show from the cockpit, as on vanilla interiors
    (#627); the door beside the eye keeps the smear rows."""
    g = glass.InteriorGlass(host=glass.Donors(windows=[], eye_z=-0.1))
    _add_side(g, "glassLR", 0.8, -0.8, -0.45)
    _add_side(g, "glassLM", 0.8, -0.3, 0.3)
    tris = g.triangles()
    quarter = [c for c, r in tris if r == "slot:side_rear"]
    door = [c for c, r in tris if r == "surface"]
    assert len(quarter) == 2 and len(door) == 2
    u0, u1, v0, v1 = glass.SLOTS["side_rear"]
    uvs = [c[1] for t in quarter for c in t]
    assert all(u0 - 1e-9 <= u <= u1 + 1e-9 and v0 - 1e-9 <= v <= v1 + 1e-9 for u, v in uvs)
    assert {round(u, 6) for u, _ in uvs} == {u0, u1} and {round(v, 6) for _, v in uvs} == {v0, v1}
    assert all(c[4] == bytes((10, 13, 0, 1)) for t in quarter for c in t)
    assert all(glass._interior_region([c[1] for c in t]) == "slot:side_rear" for t in quarter)
    assert all(glass.interior_block([c[1] for c in t]) == "surface" for t in door)
    assert g.report["glasslr/side_rear"]["surface"] == "slot:side_rear"


def test_fresh_donors_forget_what_was_taken():
    """Each conversion attempt starts with every vanilla window free."""
    crack = (((0.8, 0.5, 0.5), (0.8, 0.5, 0.55), (0.8, 0.505, 0.55)), CRACK_UV, (0.5,) * 3)
    donors = glass.Donors(windows=[_side_window((10, 13), 0.8, 0.05, 0.65, [crack], car=7)])
    donors.taken.add((7, (10, 13)))
    again = donors.fresh(eye_z=0.0)
    assert not again.taken and again.eye_z == 0.0 and again.sets == donors.sets
    assert again.window(again.sets[0]) is donors.window(donors.sets[0])


def test_a_record_with_panes_on_both_sides_is_no_donor():
    """One vanilla record holding the left and right quarter lights would put both panes'
    pieces on one window."""
    crack = (((0.8, 0.5, -0.6), (0.8, 0.5, -0.55), (0.8, 0.505, -0.55)), CRACK_UV, (0.5,) * 3)
    left = _side_window((0, 0), 0.8, -0.8, -0.45, [crack])
    right = _side_window((0, 0), -0.8, -0.8, -0.45, [])
    both = glass.HostWindow((0, 0), left.tris + right.tris, [crack])
    assert both.side is None and glass.donor_set(both) is None
    assert left.side == 1 and right.side == -1


def test_rear_window_does_not_take_the_windscreen():
    """When the host's rear glass has no cracks or shards, the converted rear window
    keeps just its own surface (#608)."""
    shard = (((0.6, 0.6, 1.0), (0.58, 0.6, 1.0), (0.6, 0.58, 1.0)), SHARD_UV, (0.5,) * 3)
    front = _host_window((0, 5), 1.4, 0.7, 1.0, [shard])
    rear = glass.HostWindow((0, 22), [(p, SMEAR_UV, (0.5,) * 3) for p in _quad(-0.6, 0.6, 0.0, 0.4, -1.2)], [])
    host = [front, rear]
    g = glass.InteriorGlass(host=host)
    for pts in _quad(-0.5, 0.5, 0.0, 0.4, -1.1):
        g.add("glassR", pts, [(0.0, 0.0, -1.0)] * 3, [0.5] * 3, bytes((0, 22, 0, 1)))
    assert {r for _, r in g.triangles()} == {"surface"}
    assert [h.kind for h in host] == ["front", "rear"] and not g.donors.taken


def test_rear_window_takes_the_host_rear_layers():
    """The host's rear glass has shards: the converted rear window takes all of them,
    whether or not the driver's eye sees them (the host draws them all; #608)."""
    z = -1.2
    shards = [(((x, 0.38, z), (x - 0.02, 0.38, z), (x, 0.36, z)), SHARD_UV, (0.5,) * 3) for x in (-0.5, 0.0, 0.5)]
    front = _host_window((0, 5), 1.4, 0.7, 1.0, [])
    rear = _host_window((0, 22), 1.2, 0.4, z, shards)
    host = [front, rear]
    g = glass.InteriorGlass(host=host)
    for pts in _quad(-0.5, 0.5, 0.0, 0.4, -1.1):
        g.add("glassR", pts, [(0.0, 0.0, -1.0)] * 3, [0.5] * 3, bytes((0, 22, 0, 1)))
    layers = [r for _, r in g.triangles() if r != "surface"]
    assert layers == ["shard_bright"] * 3
    assert g.report["glassr/rear"]["host_window"] == [0, 22]
    assert g.donors.taken == {(None, (0, 22))}


def test_deeper_than_the_window_reaches():
    """A crack 0.3 m inside a 1.4 m wide host windscreen's left edge can't go 0.3 m inside a
    0.4 m wide window: it would cross the centre to the far side, so it's left out."""
    z = 1.0
    crack = (((0.38, 0.35, z), (0.40, 0.35, z), (0.40, 0.36, z)), CRACK_UV, (0.5,) * 3)
    host = [_host_window((0, 5), 1.4, 0.7, z, [crack])]
    g = _windscreen(0.4, 0.7, z, host)
    assert {r for _, r in g.triangles()} == {"surface"}


def test_a_shard_reaching_over_the_frame_is_kept():
    """Vanilla shards are rooted at the glass's edge and reach past it, over the frame
    (#626): a shard 4 cm past the host windscreen's top edge stays on a converted
    windscreen of the same shape, where the old test (a corner at most one 1 cm cell
    outside) dropped it."""
    z = 1.0
    shard = (((0.0, 0.69, z), (0.02, 0.69, z), (0.01, 0.74, z)), SHARD_UV, (0.5,) * 3)
    host = [_host_window((0, 5), 1.4, 0.7, z, [shard])]
    assert [round(x, 3) for x in host[0].overhang[0]] == [0.0, 0.0, 0.04, 0.007]
    g = _windscreen(1.4, 0.7, z, host)
    assert [r for _, r in g.triangles() if r != "surface"] == ["shard_bright"]


def test_a_shard_no_further_past_the_glass_than_on_its_donor():
    """The window's extent for a triangle is the glass plus how far that triangle reached
    past its own window's glass, to one grid cell: a corner landing 3 cm past the glass
    is dropped when it was on the donor's glass, kept when it was 3 cm past it there."""
    pane = _windscreen(1.0, 0.5, 1.0, []).panes()["glassf/windscreen"]
    q = [_s(pane, x, y) for x, y in ((0.0, 0.48), (0.02, 0.48), (0.01, 0.53))]
    assert abs(pane.past(q[2]) - 0.03) < 1e-9 and pane.past(q[0]) == 0.0
    tri = (None, SHARD_UV, (0.5,) * 3)
    args = (pane, tri, q, q[0], q[0], 0.0, b"\0\0\0\0", [(0.0, 0.0, 1.0)] * 3, [0.0] * 3)
    assert glass.InteriorGlass._place(*args, (0.0, 0.0, 0.0, 0.0)) == []
    assert len(glass.InteriorGlass._place(*args, (0.0, 0.0, 0.03, 0.0))) == 1


def _s(pane, x, y):
    """The plane point of the car-space point (x, y) on a windscreen facing +z."""
    p = (x, y, 1.0)
    return (glass._dot(p, pane.a), glass._dot(p, pane.b))


def test_the_window_glass_is_closed_by_the_exterior():
    """A vanilla windscreen's interior smear is a frame with an open centre; the exterior
    glass on its panel record is the whole pane (#626): a crack in the centre is on the
    window's glass, not 0.2 m past it."""
    z = 1.0
    top = [(p, SMEAR_UV, (0.5,) * 3) for p in _quad(-0.7, 0.7, 0.55, 0.7, z)]
    crack = (((0.0, 0.3, z), (0.05, 0.3, z), (0.05, 0.303, z)), CRACK_UV, (0.5,) * 3)
    open_centre = glass.HostWindow((0, 5), [*top, crack], [crack])
    closed = glass.HostWindow((0, 5), [*top, crack], [crack], exterior=_quad(-0.7, 0.7, 0.0, 0.7, z + 0.005))
    assert min(open_centre.overhang[0]) > 0.2
    assert closed.overhang[0] == (0.0, 0.0, 0.0, 0.0)


def test_a_crack_line_moves_as_one_piece():
    """A crack line of slivers sharing vertices, rooted at the host's left edge and running
    in towards the centre at an angle, keeps its shape on a smaller window: the slivers
    stay joined, as vanilla windscreens that share a crack pattern keep them (#459)."""
    z = 1.0
    line = [(0.70 - 0.03 * i, 0.30 + 0.012 * i) for i in range(9)]  # 24 cm, 22 degrees off the axis
    crack = []
    for (x0, y0), (x1, y1) in itertools.pairwise(line):
        crack.append((((x0, y0, z), (x1, y1, z), (x1, y1 + 0.003, z)), CRACK_UV, (0.5,) * 3))
    host = [_host_window((0, 5), 1.4, 0.7, z, crack)]
    g = _windscreen(1.0, 0.5, z, host)
    tris = [[c[0] for c in corners] for corners, r in g.triangles() if r == "crack"]
    assert len(tris) == len(crack)
    for a, b in itertools.pairwise(tris):
        assert math.dist(a[1], b[0]) < 1e-6  # still joined
    ends = (tris[0][0], tris[-1][1])
    assert abs(math.dist(*ends) - math.dist(line[0], line[-1])) < 1e-6  # same length


def test_shards_keep_the_host_facing():
    """A host shard facing into the cabin (-z on a windscreen facing +z) and one facing
    out keep their own facing on the converted window, as normals: vanilla stores each
    crack and shard vertex's own triangle facing, not the glass's outward normal."""
    z = 1.0
    inward = ((0.68, 0.68, z), (0.68, 0.66, z), (0.66, 0.68, z))  # winding faces -z
    outward = ((-0.68, 0.68, z), (-0.68, 0.66, z), (-0.66, 0.68, z))  # faces +z
    overlay = [(inward, SHARD_UV, (0.5,) * 3), (outward, SHARD_UV, (0.5,) * 3, ((0.0, 0.0, 1.0),) * 3)]
    host = [_host_window((0, 5), 1.4, 0.7, z, overlay)]
    g = _windscreen(1.0, 0.5, 1.1, host)
    tris = [corners for corners, r in g.triangles() if r != "surface"]
    assert len(tris) == 2
    by_side = {corners[0][0][0] > 0: corners for corners in tris}
    for left, sign in ((True, -1.0), (False, 1.0)):
        for corner in by_side[left]:
            assert abs(corner[2][2] - sign) < 1e-6, (left, corner[2])
        pts = [c[0] for c in by_side[left]]
        facing = glass._cross(glass._sub(pts[1], pts[0]), glass._sub(pts[2], pts[0]))
        assert facing[2] * sign > 0  # the winding came along too: normal and facing agree


def test_a_crack_fin_keeps_its_height():
    """Vanilla crack lines are fins standing across the glass: a crack quad rooted on
    the host windscreen (z 1.0) and reaching 4 mm out of it (+z, the window's outward
    side) keeps its 4 mm on the converted window instead of being flattened onto the
    glass, where it would have no area."""
    z, h = 1.0, 0.004
    root = ((0.60, 0.60, z), (0.62, 0.60, z))
    top = ((0.60, 0.60, z + h), (0.62, 0.60, z + h))
    fin = [(root[0], root[1], top[1]), (root[0], top[1], top[0])]
    host = [_host_window((0, 5), 1.4, 0.7, z, [(t, CRACK_UV, (0.5,) * 3) for t in fin])]
    g = _windscreen(1.0, 0.5, 1.1, host)
    tris = [[c[0] for c in corners] for corners, r in g.triangles() if r == "crack"]
    assert len(tris) == 2
    zs = sorted({round(p[2], 6) for t in tris for p in t})
    assert zs == [round(1.1 - glass.LIFT, 6), round(1.1 - glass.LIFT + h, 6)]
    area = sum(
        math.sqrt(glass._dot(c, c)) / 2
        for c in (glass._cross(glass._sub(t[1], t[0]), glass._sub(t[2], t[0])) for t in tris)
    )
    assert abs(area - 0.02 * h) < 1e-6


def test_a_wide_triangular_fin_keeps_its_apex_height():
    """A triangular fin 4 cm wide, its apex 4 mm out of the host windscreen over the
    middle of its root: no other host vertex lies within 2 cm of the apex (the host's
    glass there is only its far corners), and the apex still keeps its 4 mm on the
    converted window while both root corners land on the glass."""
    z, h = 1.0, 0.004
    fin = ((0.60, 0.60, z), (0.64, 0.60, z), (0.62, 0.60, z + h))
    host = [_host_window((0, 5), 1.4, 0.7, z, [(fin, CRACK_UV, (0.5,) * 3)])]
    g = _windscreen(1.0, 0.5, 1.1, host)
    tris = [[c[0] for c in corners] for corners, r in g.triangles() if r == "crack"]
    assert len(tris) == 1
    zs = sorted(round(p[2], 6) for p in tris[0])
    assert zs == [round(1.1 - glass.LIFT, 6)] * 2 + [round(1.1 - glass.LIFT + h, 6)]


def test_fin_heights_are_above_the_fin_root():
    """Each corner's height is how far it stands outward of the nearest corner it
    shares a triangle with: a slab wall's top over its root, 0 at the root, and the
    window's own tilt along a long root line does not raise either root."""
    n = (0.0, 0.0, 1.0)
    # wall 3 mm high on glass tilted 1 in 5 along x (the root line climbs 6 mm over 3 cm)
    r0, r1 = (0.0, 0.0, 0.0), (0.03, 0.0, 0.006)
    t0, t1 = (0.0, 0.0, 0.003), (0.03, 0.0, 0.009)
    heights = glass._fin_heights([(r0, r1, t1), (r0, t1, t0)], n)
    assert [[round(x, 6) for x in hs] for hs in heights] == [[0.0, 0.0, 0.003], [0.0, 0.003, 0.003]]


def test_pieces():
    """Triangles sharing a corner (each coordinate within one 1/4096 m position step)
    are one piece; corners two steps apart, or a corner over another along the
    normal (a layer above it), are not."""
    s = glass.PIECE_STEP
    a = ((0, 0, 0), (1, 0, 0), (0, 1, 0))
    b = ((1 + s, 0, -s), (2, 0, 0), (1, 1, 0))  # one step on two axes: a's corner
    c = ((2 + 2 * s, 0, 0), (3, 0, 0), (2, 1, 0))  # two steps from b's
    d = ((0, 1, 12 * s), (0, 2, 0), (-1, 2, 0))  # 3 mm over a's corner
    assert sorted(sorted(p) for p in glass._pieces([a, b, c, d])) == [[0, 1], [2], [3]]


def test_cockpit_glass_takes_the_lexan_binding():
    """The MC12's cockpit carbin names its windscreen glassF where the main carbin says
    lexanF: the cockpit pane takes lexanF's panel, not the chassis (#459)."""
    from types import SimpleNamespace

    from dsfforza.convert.forza2dsf.vertices import interior_glass_skin

    sub = SimpleNamespace(lod=1)
    lexan = SimpleNamespace(name="lexanF", subsections=[sub])
    glass_own = SimpleNamespace(name="glassR", subsections=[SimpleNamespace(lod=1)])
    lexan_r = SimpleNamespace(name="lexanR", subsections=[SimpleNamespace(lod=1)])
    car = SimpleNamespace(body=[lexan, glass_own, lexan_r])
    pairs = {id(sub): (0, 4), id(glass_own.subsections[0]): (0, 20), id(lexan_r.subsections[0]): (0, 21)}
    dmg = SimpleNamespace(assignment=lambda *_: {(k, 0): v for k, v in pairs.items()}, bound=lambda pair: pair)
    skin = interior_glass_skin(dmg, car, SimpleNamespace(lods={"full": 1}))
    assert skin["glassF"] == skin["lexanF"] == bytes((0, 4, 0, 1))
    assert skin["glassR"] == bytes((0, 20, 0, 1))  # a glass section of its own keeps its own


def test_host_rim_uses_glass_not_overlay():
    """HostWindow.rim and DonorSet measure the window's glass (HostWindow.glass),
    not its overhanging crack/shard set (#629)."""
    z = 1.0
    overhanging = (
        ((-0.75, 0.70, z), (-0.70, 0.75, z), (-0.68, 0.68, z)),
        SHARD_UV,
        (0.5,) * 3,
    )
    host = _host_window((0, 3), 1.4, 0.7, z, [overhanging])
    glass_rim = glass._Rim(host.glass)
    frame_rim = glass._Rim(host.frame[3])
    assert host.rim.centre == glass_rim.centre
    assert host.rim.half == glass_rim.half
    assert host.rim.reach == glass_rim.reach
    assert frame_rim.half[0] > glass_rim.half[0] + 0.01  # frame[3] was inflated by the shard
    assert frame_rim.half[1] > glass_rim.half[1] + 0.01
    ds = glass.donor_set(host)
    assert ds is not None
    assert ds.centre == glass_rim.centre and ds.half == glass_rim.half and ds.reach == tuple(glass_rim.reach)


def test_open_centre_windscreen_with_overhanging_shards_is_identity_on_own_glass():
    """A vanilla open-centre windscreen (top smear + exterior glass) with overhanging
    shards placed onto a converted windscreen of the same shape drops 0 triangles and
    places every shard at 0.0 mm inward shift (#629)."""
    z = 1.0
    top_smear = [(p, SMEAR_UV, (0.5,) * 3) for p in _quad(-0.7, 0.7, 0.55, 0.7, z)]
    left_pillar = [(p, SMEAR_UV, (0.5,) * 3) for p in _quad(0.62, 0.7, 0.0, 0.55, z)]
    right_pillar = [(p, SMEAR_UV, (0.5,) * 3) for p in _quad(-0.7, -0.62, 0.0, 0.55, z)]
    # Top-right shard overhanging 4.6 cm past top edge; bottom-centre shard 2.8 cm past bottom edge.
    top_right = (((-0.60, 0.69, z), (-0.56, 0.69, z), (-0.58, 0.746, z)), SHARD_UV, (0.5,) * 3)
    bot_centre = (((-0.02, 0.01, z), (0.02, 0.01, z), (0.0, -0.028, z)), SHARD_UV, (0.5,) * 3)
    overlay = [top_right, bot_centre]
    host = glass.HostWindow(
        (0, 3),
        top_smear + left_pillar + right_pillar + overlay,
        overlay,
        car=139,
        exterior=_quad(-0.7, 0.7, 0.0, 0.7, z + 0.005),
    )
    g = _windscreen(1.4, 0.7, z, [host])
    placed = [[c[0] for c in corners] for corners, r in g.triangles() if r != "surface"]
    assert len(placed) == 2
    assert g.report["glassf/windscreen"]["donor_rms_mm"] == 0.0
    # Each shard corner keeps its exact (x, y) on the glass (0.0 mm inward pull)
    placed_xy = sorted(tuple(sorted((round(p[0], 5), round(p[1], 5)) for p in tri)) for tri in placed)
    orig_xy = sorted(tuple(sorted((round(p[0], 5), round(p[1], 5)) for p in tri[0])) for tri in overlay)
    assert placed_xy == orig_xy


def test_host_rim_falls_back_when_no_smear_or_exterior():
    """A vanilla window with overlay triangles only (no smear and no exterior glass)
    still builds a rim from its fallback pane and produces a DonorSet."""
    z = 1.0
    overlay = [(p, SHARD_UV, (0.5,) * 3) for p in _quad(-0.4, 0.4, 0.0, 0.3, z)]
    host = glass.HostWindow((0, 0), list(overlay), overlay, car=231)
    assert host.rim is not None
    assert glass.donor_set(host) is not None


def test_donor_library_passes_exterior_when_building_sets():
    """donor_library passes each car's exterior VEHC entry into host_windows when
    building DonorSets (and bumps DONOR_CACHE_VERSION >= 2 so stale pickles are ignored)."""
    import tempfile
    from unittest import mock

    from dsfforza.formats import chnk, vehicles

    assert glass.DONOR_CACHE_VERSION >= 2
    seen_calls: list[tuple[int, object]] = []

    def fake_open_shallow(_stream, ssic_depth=2):
        assert ssic_depth == 2
        return ["int_10", "ext_10", "int_20"], None, [(1010, 0, 1), (2010, 1, 2), (1020, 2, 1)]

    def fake_parse_entry(_stream, entry):
        return f"parsed:{entry}"

    def fake_host_windows(_stream, _vehc, car=None, exterior=None):
        seen_calls.append((car, exterior))
        shard = (((0.6, 0.6, 1.0), (0.58, 0.6, 1.0), (0.6, 0.58, 1.0)), SHARD_UV, (0.5,) * 3)
        w = _host_window((0, 5), 1.4, 0.7, 1.0, [shard])
        w.car = car
        w.kind = "front"
        return [w]

    with tempfile.TemporaryFile() as fh:
        fh.write(b"fake")
        fh.flush()
        with (
            mock.patch.dict(glass._LIBRARY, {}, clear=True),
            mock.patch.object(glass, "_donor_cache_dir", return_value=None),
            mock.patch.object(vehicles, "open_shallow", side_effect=fake_open_shallow),
            mock.patch.object(chnk, "parse_entry", side_effect=fake_parse_entry),
            mock.patch.object(glass, "host_windows", side_effect=fake_host_windows),
        ):
            donors = glass.donor_library(fh)
            assert seen_calls == [(10, "parsed:ext_10"), (20, None)]
            assert len(donors.sets) == 2
            seen_calls.clear()
            w10 = donors.window(donors.sets[0])
            assert w10.car == 10
            assert seen_calls == [(10, "parsed:ext_10")]


def test_wraparound_aeroscreen_uses_windscreen_slot_before_sideways():
    """A wraparound glassF/lexanF aeroscreen (like JAG_DType_56) whose projected area is
    larger along x than z still classifies as ("front", 0) and picks a windscreen donor
    instead of a side-window donor (#614)."""
    # Front strip facing +z (0.4 x 0.4 = 0.16 m2) plus a deeper side wrap facing -x
    # (0.7 x 0.4 = 0.28 m2): _sideways is True, yet SlotMapper knows glassF is
    # windscreen.
    front_tris = _quad(-0.4, 0.0, 0.5, 0.9, 0.4)
    side_wrap = [
        ((-0.4, 0.5, -0.3), (-0.4, 0.5, 0.4), (-0.4, 0.9, 0.4)),
        ((-0.4, 0.5, -0.3), (-0.4, 0.9, 0.4), (-0.4, 0.9, -0.3)),
    ]
    aeroscreen = front_tris + side_wrap
    assert glass._sideways(aeroscreen)

    front_shard = (((0.18, 0.38, 1.0), (0.16, 0.38, 1.0), (0.18, 0.36, 1.0)), SHARD_UV, (0.5,) * 3)
    side_crack = (((-0.8, 0.5, 0.0), (-0.8, 0.5, 0.05), (-0.8, 0.505, 0.05)), CRACK_UV, (0.5,) * 3)
    front_donor = _host_window((0, 5), 0.6, 0.4, 1.0, [front_shard])
    front_donor.car = 205
    side_donor = _side_window((15, 19), -0.8, -0.3, 0.4, [side_crack], car=186)

    for section in ("glassF", "lexanF"):
        donors = glass.Donors(windows=[front_donor, side_donor], eye_z=-0.2)
        g = glass.InteriorGlass(host=donors)
        for pts in aeroscreen:
            g.add(section, pts, [(0.0, 0.0, 1.0)] * 3, [0.5] * 3, b"\x00\x05\x00\x01")
        group = f"{section.lower()}/windscreen"
        assert g._kind(group) == ("front", 0)
        assert not g._behind_eye(group)
        layers = [r for _, r in g.triangles() if r != "surface"]
        assert layers == ["shard_bright"]
        assert g.report[group]["donor_car"] == 205
        assert g.report[group]["surface"] == "surface"


def test_wraparound_rear_window_uses_rear_slot_and_is_not_behind_eye():
    """A wraparound glassR/lexanR rear window whose projected area is larger along x
    than z stays ("rear", 0) and is never treated as side glass behind the eye (#614)."""
    rear_tris = _quad(-0.2, 0.2, 0.5, 0.8, -1.0)
    side_wings = [
        ((0.2, 0.5, -1.0), (0.2, 0.5, -0.4), (0.2, 0.8, -0.4)),
        ((0.2, 0.5, -1.0), (0.2, 0.8, -0.4), (0.2, 0.8, -1.0)),
    ]
    wrap_rear = rear_tris + side_wings
    assert glass._sideways(wrap_rear)

    front_dummy = _host_window((0, 5), 1.4, 0.7, 1.0, [])
    front_dummy.car = 10
    rear_shard = (((0.18, 0.28, -1.0), (0.16, 0.28, -1.0), (0.18, 0.26, -1.0)), SHARD_UV, (0.5,) * 3)
    rear_donor = _host_window((0, 22), 0.5, 0.3, -1.0, [rear_shard])
    rear_donor.car = 10
    side_crack = (((0.8, 0.5, -0.8), (0.8, 0.5, -0.75), (0.8, 0.505, -0.75)), CRACK_UV, (0.5,) * 3)
    side_donor = _side_window((10, 13), 0.8, -1.0, -0.4, [side_crack], car=20)

    for section in ("glassR", "lexanR"):
        donors = glass.Donors(windows=[front_dummy, rear_donor, side_donor], eye_z=0.0)
        g = glass.InteriorGlass(host=donors)
        for pts in wrap_rear:
            g.add(section, pts, [(0.0, 0.0, -1.0)] * 3, [0.5] * 3, b"\x00\x16\x00\x01")
        group = f"{section.lower()}/rear"
        assert g._kind(group) == ("rear", 0)
        assert not g._behind_eye(group)
        layers = [r for _, r in g.triangles() if r != "surface"]
        assert layers == ["shard_bright"]
        assert g.report[group]["donor_car"] == 10
        assert g.report[group]["surface"] == "surface"


def test_named_side_roof_and_generic_glass_kind_classification():
    """Side sections, roof glass, lamp covers, and unnamed/generic sections keep their
    expected _kind and _behind_eye classification."""
    g = glass.InteriorGlass(host=glass.Donors(windows=[], eye_z=-0.1))
    # Named side windows: ahead of eye -> ("side", +/-1), behind eye -> None
    _add_side(g, "glassLF", 0.8, -0.2, 0.4)
    _add_side(g, "glassRF", -0.8, -0.2, 0.4)
    _add_side(g, "glassLR", 0.8, -0.8, -0.3)
    # Named flat roof glass (glassT): slot side_front, not sideways -> None
    roof_pts = [
        ((0.0, 1.2, 0.0), (0.5, 1.2, 0.0), (0.5, 1.2, 0.5)),
        ((0.0, 1.2, 0.0), (0.5, 1.2, 0.5), (0.0, 1.2, 0.5)),
    ]
    for pts in roof_pts:
        g.add("glassT", pts, [(0.0, 1.0, 0.0)] * 3, [0.5] * 3, b"\x00\x00\x00\x01")
    # Lamp cover: never takes window layers or behind-eye slot
    for pts in (((0.7, 0.5, 1.5), (0.7, 0.5, 1.8), (0.7, 0.7, 1.8)),):
        g.add("glassLHL", pts, [(1.0, 0.0, 0.0)] * 3, [0.5] * 3, b"\x00\x00\x00\x01")
    # Unnamed / generic section: classified by geometry (facing + position)
    for pts in _quad(-0.5, 0.5, 0.5, 0.9, 0.8):
        g.add("window", pts, [(0.0, 0.0, 1.0)] * 3, [0.5] * 3, b"\x00\x05\x00\x01")
    for pts in _quad(-0.5, 0.5, 0.5, 0.9, -0.9):
        g.add("window", pts, [(0.0, 0.0, -1.0)] * 3, [0.5] * 3, b"\x00\x16\x00\x01")
    _add_side(g, "window", 0.8, -0.2, 0.4)
    _add_side(g, "window", -0.8, -0.8, -0.3)
    for pts in roof_pts:
        g.add("window", pts, [(0.0, 1.0, 0.0)] * 3, [0.5] * 3, b"\x00\x00\x00\x01")

    assert g._kind("glasslf/side_front") == ("side", 1)
    assert g._kind("glassrf/side_front") == ("side", -1)
    assert g._kind("glasslr/side_rear") is None and g._behind_eye("glasslr/side_rear")
    assert g._kind("glasst/side_front") is None and not g._behind_eye("glasst/side_front")
    assert g._kind("glasslhl/lamp/l") is None and not g._behind_eye("glasslhl/lamp/l")
    assert g._kind("window/windscreen") == ("front", 0)
    assert g._kind("window/rear") == ("rear", 0)
    assert g._kind("window/side_front/l") == ("side", 1)
    assert g._kind("window/side_rear/r") is None and g._behind_eye("window/side_rear/r")
    assert g._kind("window/roof") is None and not g._behind_eye("window/roof")


def _sloped_side_quad(x_bot, x_top, y_bot, y_top, z0, z1):
    """A side window tilted inward by tumblehome (bottom outer edge x_bot -> top inner edge x_top)."""
    a, b, c, d = (x_bot, y_bot, z0), (x_bot, y_bot, z1), (x_top, y_top, z1), (x_top, y_top, z0)
    return [(a, b, c), (a, c, d)]


def test_steeply_sloped_named_side_windows_ahead_of_eye_take_side_donors():
    """Steeply sloped (>45 deg tumblehome) named side windows ahead of eye_z (like
    Countach, EB110, Mantide, 330 P4) fail _sideways yet classify as ("side", +/-1)
    and take side-window crack and shard donors (#766)."""
    # ~58 deg inward tumblehome: dx = 0.34 m, dy = 0.21 m -> ay > ax >> az
    left_tris = _sloped_side_quad(0.85, 0.51, 0.30, 0.51, -0.18, 0.55)
    right_tris = _sloped_side_quad(-0.85, -0.51, 0.30, 0.51, -0.18, 0.55)
    assert not glass._sideways(left_tris) and not glass._sideways(right_tris)

    left_crack = (((0.8, 0.5, 0.0), (0.8, 0.5, 0.05), (0.8, 0.505, 0.05)), CRACK_UV, (0.5,) * 3)
    right_crack = (((-0.8, 0.5, 0.0), (-0.8, 0.5, 0.05), (-0.8, 0.505, 0.05)), CRACK_UV, (0.5,) * 3)
    left_donor = _side_window((10, 13), 0.8, -0.2, 0.55, [left_crack], car=200)
    right_donor = _side_window((8, 9), -0.8, -0.2, 0.55, [right_crack], car=200)

    for sec_l, sec_r, slot in (
        ("glassLF", "glassRF", "side_front"),
        ("lexanLF", "lexanRF", "side_front"),
        ("glassLM", "glassRM", "side_rear"),
    ):
        donors = glass.Donors(windows=[left_donor, right_donor], eye_z=0.04)
        g = glass.InteriorGlass(host=donors)
        n_l = glass._unit((0.21, 0.34, 0.0))
        n_r = glass._unit((-0.21, 0.34, 0.0))
        for pts in left_tris:
            g.add(sec_l, pts, [n_l] * 3, [0.5] * 3, bytes((7, 8, 0, 1)))
        for pts in right_tris:
            g.add(sec_r, pts, [n_r] * 3, [0.5] * 3, bytes((5, 6, 0, 1)))
        gl, gr = f"{sec_l.lower()}/{slot}", f"{sec_r.lower()}/{slot}"
        assert g._kind(gl) == ("side", 1) and not g._behind_eye(gl)
        assert g._kind(gr) == ("side", -1) and not g._behind_eye(gr)
        layers = [r for _, r in g.triangles() if r != "surface"]
        assert layers == ["crack", "crack"]
        assert g.report[gl]["donor_car"] == 200 and g.report[gl]["crack_triangles"] == 1
        assert g.report[gr]["donor_car"] == 200 and g.report[gr]["crack_triangles"] == 1


def test_steeply_sloped_named_quarter_lights_behind_eye_use_exterior_slot():
    """Steeply sloped (>45 deg tumblehome) named quarter-light side windows wholly behind
    eye_z (including panes smaller than MIN_WINDOW_AREA, like JOS_JT1_10 lexanLR) use the
    exterior side_rear slot instead of smear (#766, #627)."""
    # ~65 deg tumblehome behind eye_z = 0.04
    ql_tris = _sloped_side_quad(0.85, 0.50, 0.35, 0.51, -0.46, -0.28)
    # Small (< MIN_WINDOW_AREA = 0.02 m2) sloped lexanLR behind eye_z = 0.04
    small_tris = _sloped_side_quad(0.56, 0.46, 0.40, 0.48, -0.55, -0.45)
    assert not glass._sideways(ql_tris) and not glass._sideways(small_tris)

    g = glass.InteriorGlass(host=glass.Donors(windows=[], eye_z=0.04))
    n_l = glass._unit((0.16, 0.35, 0.0))
    for pts in ql_tris:
        g.add("glassLR", pts, [n_l] * 3, [0.5] * 3, bytes((0, 0, 0, 1)))
    for pts in small_tris:
        g.add("lexanLR", pts, [n_l] * 3, [0.5] * 3, bytes((0, 0, 0, 1)))

    assert g._kind("glasslr/side_rear") is None and g._behind_eye("glasslr/side_rear")
    assert g._kind("lexanlr/side_rear") is None and g._behind_eye("lexanlr/side_rear")
    tris = g.triangles()
    assert [r for _, r in tris] == ["slot:side_rear"] * 4
    assert g.report["glasslr/side_rear"]["surface"] == "slot:side_rear"
    assert g.report["lexanlr/side_rear"]["surface"] == "slot:side_rear"
    assert g.report["lexanlr/side_rear"]["area"] < glass.MIN_WINDOW_AREA


def test_misnamed_non_side_sections_stay_excluded():
    """Forza's misnamed non-side sections under glassLF/RF/LM/RM / lexanLF/RF (front
    headlight covers, forward aero deflectors, centreline-spanning rear cabin bulkheads),
    horizontal glass, and glassT/lexanT roofs are never classified as side windows (#766)."""
    left_crack = (((0.8, 0.5, 0.0), (0.8, 0.5, 0.05), (0.8, 0.505, 0.05)), CRACK_UV, (0.5,) * 3)
    right_crack = (((-0.8, 0.5, 0.0), (-0.8, 0.5, 0.05), (-0.8, 0.505, 0.05)), CRACK_UV, (0.5,) * 3)
    donors = glass.Donors(
        windows=[
            _side_window((10, 13), 0.8, -0.5, 1.8, [left_crack], car=10),
            _side_window((8, 9), -0.8, -0.5, 1.8, [right_crack], car=10),
        ],
        eye_z=0.05,
    )
    g = glass.InteriorGlass(host=donors)

    # 1. Front headlight cover named lexanLF (FER_2_312PB_72: faces +z/+y, az > ax, material=glass)
    headlight = [
        ((0.52, 0.10, 1.82), (0.78, 0.10, 1.80), (0.78, 0.35, 1.56)),
        ((0.52, 0.10, 1.82), (0.78, 0.35, 1.56), (0.52, 0.35, 1.56)),
    ]
    for pts in headlight:
        g.add("lexanLF", pts, [(0.1, 0.7, 0.7)] * 3, [0.5] * 3, b"\x00\x00\x00\x01", material="glass")

    # 2. Forward aero deflector named lexanRF (MER_SLRStirlingMoss_10: faces +z, az >> ax)
    for pts in _quad(-0.54, -0.20, 0.70, 0.75, 0.10):
        g.add("lexanRF", pts, [(0.0, 0.0, 1.0)] * 3, [0.5] * 3, b"\x00\x00\x00\x01", material="glass")

    # 3. Rear cabin-to-engine bulkhead named glassRM (FOR_GT_05 / ALF_33Stradale_68: spans x=0, faces -z, behind eye)
    for pts in _quad(-0.80, 0.80, 0.30, 0.65, -0.62):
        g.add("glassRM", pts, [(0.0, 0.0, -1.0)] * 3, [0.5] * 3, b"\x00\x00\x00\x01", material="window")

    # 4. Purely horizontal pane accidentally named glassLM (ax == az == 0)
    flat_left = [
        ((0.2, 1.1, 0.0), (0.7, 1.1, 0.0), (0.7, 1.1, 0.5)),
        ((0.2, 1.1, 0.0), (0.7, 1.1, 0.5), (0.2, 1.1, 0.5)),
    ]
    for pts in flat_left:
        g.add("glassLM", pts, [(0.0, 1.0, 0.0)] * 3, [0.5] * 3, b"\x00\x00\x00\x01")

    # 5. Centreline-spanning sloped canopy named glassLR (ax > az, ay > ax, but crosses x=0)
    for pts in _sloped_side_quad(0.6, 0.2, 0.3, 0.5, -0.5, -0.2) + _sloped_side_quad(-0.6, -0.2, 0.3, 0.5, -0.5, -0.2):
        g.add("glassLR", pts, [(0.0, 1.0, 0.0)] * 3, [0.5] * 3, b"\x00\x00\x00\x01")

    # 6. Roof glass named glassT and lexanT behind eye
    roof_rear = [
        ((-0.4, 1.2, -0.6), (0.4, 1.2, -0.6), (0.4, 1.2, -0.2)),
        ((-0.4, 1.2, -0.6), (0.4, 1.2, -0.2), (-0.4, 1.2, -0.2)),
    ]
    for pts in roof_rear:
        g.add("glassT", pts, [(0.0, 1.0, 0.0)] * 3, [0.5] * 3, b"\x00\x00\x00\x01")
        g.add("lexanT", pts, [(0.0, 1.0, 0.0)] * 3, [0.5] * 3, b"\x00\x00\x00\x01")

    for group in (
        "lexanlf/side_front",
        "lexanrf/side_front",
        "glassrm/side_rear",
        "glasslm/side_rear",
        "glasslr/side_rear",
        "glasst/side_front",
        "lexant/side_front",
    ):
        assert g._kind(group) is None, group
        assert not g._behind_eye(group), group

    tris = g.triangles()
    assert {r for _, r in tris} == {"surface"}
    assert not donors.taken


def test_steeply_sloped_host_door_windows_classify_as_side_donors():
    """Steeply sloped (>45 deg tumblehome) vanilla door windows (like Countach 210 at
    52.7 deg) classify as sideways side donors (kind="side", side=+/-1), frame along -z
    like side glass, and serve side windows instead of rear windows (#775)."""
    # ~53 deg inward tumblehome matching Countach 210 (dx=0.28, dy=0.21, dz=1.04)
    right_quad = _sloped_side_quad(-0.80, -0.52, 0.08, 0.29, -0.24, 0.80)
    left_quad = _sloped_side_quad(0.80, 0.52, 0.08, 0.29, -0.24, 0.80)
    assert not glass._sideways(right_quad) and not glass._sideways(left_quad)

    r_crack = (((-0.66, 0.18, 0.20), (-0.66, 0.18, 0.25), (-0.65, 0.19, 0.25)), CRACK_UV, (0.5,) * 3)
    l_crack = (((0.66, 0.18, 0.20), (0.66, 0.18, 0.25), (0.65, 0.19, 0.25)), CRACK_UV, (0.5,) * 3)
    front = _host_window((0, 5), 1.4, 0.7, 0.9, [])
    rear = _host_window((0, 23), 0.6, 0.12, -0.6, [])
    right_door = glass.HostWindow(
        (5, 6),
        [(p, SMEAR_UV, (0.5,) * 3) for p in right_quad] + [r_crack],
        [r_crack],
        car=210,
        exterior=right_quad,
    )
    left_door = glass.HostWindow(
        (7, 8),
        [(p, SMEAR_UV, (0.5,) * 3) for p in left_quad] + [l_crack],
        [l_crack],
        car=210,
        exterior=left_quad,
    )
    glass.host_kinds([front, rear, right_door, left_door])

    assert (front.sideways, front.kind, front.side) == (False, "front", 0)
    assert (rear.sideways, rear.kind, rear.side) == (False, "rear", 0)
    assert (right_door.sideways, right_door.kind, right_door.side) == (True, "side", -1)
    assert (left_door.sideways, left_door.kind, left_door.side) == (True, "side", 1)

    # Framed along -z (u axis has |a_z| > 0.9), not along x like a rear window
    assert abs(right_door.frame[0][2]) > 0.9 and abs(left_door.frame[0][2]) > 0.9

    # DonorSets have kind="side" and side=+/-1
    dr, dl = glass.donor_set(right_door), glass.donor_set(left_door)
    assert dr is not None and (dr.kind, dr.side) == ("side", -1)
    assert dl is not None and (dl.kind, dl.side) == ("side", 1)

    # A converted rear window does NOT pick the sloped doors; converted side windows do.
    donors = glass.Donors(windows=[front, rear, right_door, left_door], eye_z=0.0)
    g = glass.InteriorGlass(host=donors)
    for pts in _quad(-0.5, 0.5, 0.2, 0.6, -1.0):
        g.add("glassR", pts, [(0.0, 0.0, -1.0)] * 3, [0.5] * 3, b"\x00\x17\x00\x01")
    for pts in right_quad:
        g.add("glassRF", pts, [glass._unit((-0.21, 0.28, 0.0))] * 3, [0.5] * 3, b"\x05\x06\x00\x01")
    for pts in left_quad:
        g.add("glassLF", pts, [glass._unit((0.21, 0.28, 0.0))] * 3, [0.5] * 3, b"\x07\x08\x00\x01")
    g.triangles()
    assert g.report["glassr/rear"].get("host_window") is None
    assert g.report["glassrf/side_front"]["host_window"] == [5, 6]
    assert g.report["glasslf/side_front"]["host_window"] == [7, 8]
    assert g.report["glassrf/side_front"]["donor_rms_mm"] == 0.0
    assert g.report["glasslf/side_front"]["donor_rms_mm"] == 0.0


def test_host_window_sideways_excludes_wraparound_rear_and_split_rear_doors():
    """Wraparound windscreens/rear windows spanning x=0 (even when ay > ax > az) and
    single-sided rear barn doors facing aft (az > ax, like Vandura 200) stay non-sideways
    with side=0 (#775)."""
    # Wraparound rear window spanning x=0 with ax > az and ay > ax
    wrap_rear = _sloped_side_quad(0.75, 0.45, 0.30, 0.50, -1.4, -0.5) + _sloped_side_quad(
        -0.75, -0.45, 0.30, 0.50, -1.4, -0.5
    )
    ax, ay, az = glass._projected_areas(wrap_rear)
    assert ay > ax > az
    w_wrap = glass.HostWindow((0, 0), [(p, SMEAR_UV, (0.5,) * 3) for p in wrap_rear], [])
    assert not w_wrap.sideways and w_wrap.side == 0

    # Single-sided rear barn door on x < 0 facing -z (az >> ax)
    barn = _quad(-0.60, -0.05, 1.10, 1.55, -2.60)
    w_barn = glass.HostWindow((20, 24), [(p, SMEAR_UV, (0.5,) * 3) for p in barn], [])
    assert not w_barn.sideways and w_barn.side == 0


def test_exterior_matches_keeps_steeply_tumbled_side_glass():
    """_exterior_matches keeps >45 deg tumbled exterior triangles on side HostWindows
    while rejecting opposite-side triangles and fore/aft edge strips (#775)."""
    right_quad = _sloped_side_quad(-0.80, -0.52, 0.08, 0.29, -0.24, 0.80)
    left_quad = _sloped_side_quad(0.80, 0.52, 0.08, 0.29, -0.24, 0.80)
    fore_edge = _quad(-0.80, -0.78, 0.08, 0.29, 0.80)
    w_right = glass.HostWindow((5, 6), [(p, SMEAR_UV, (0.5,) * 3) for p in right_quad], [])
    assert w_right.sideways and w_right.side == -1
    assert all(glass._exterior_matches(p, w_right) for p in right_quad)
    assert not any(glass._exterior_matches(p, w_right) for p in left_quad)
    assert not any(glass._exterior_matches(p, w_right) for p in fore_edge)

    # Non-sideways windscreen keeps fore/aft triangles and rejects sideways edge strips
    w_front = _host_window((0, 5), 1.4, 0.7, 1.0, [])
    side_strip = (((0.70, 0.0, 0.99), (0.70, 0.0, 1.01), (0.70, 0.7, 1.01)),)
    assert glass._exterior_matches(_quad(-0.7, 0.7, 0.0, 0.7, 1.0)[0], w_front)
    assert not glass._exterior_matches(side_strip[0], w_front)


def test_host_kinds_ignores_one_sided_pieces_ahead_of_windscreen():
    """One-sided non-sideways pieces ahead of the windscreen (headlights on 216,
    spotlight/mirror glass on 302) do not steal kind="front" from the centreline-spanning
    windscreen, so the windscreen enters the front donor pool instead of rear (#855)."""
    ws_shard = (((0.60, 0.48, 0.85), (0.58, 0.48, 0.85), (0.60, 0.46, 0.85)), SHARD_UV, (0.5,) * 3)
    rear_shard = (((0.35, 0.42, -1.1), (0.33, 0.42, -1.1), (0.35, 0.40, -1.1)), SHARD_UV, (0.5,) * 3)
    # One-sided headlight/mirror pieces strictly on x < 0 or x > 0 ahead of windscreen
    headlight_r = glass.HostWindow(
        (10, 12), [(p, SMEAR_UV, (0.5,) * 3) for p in _quad(-0.80, -0.47, -0.05, 0.10, 1.82)], [], car=216
    )
    headlight_l = glass.HostWindow(
        (11, 13), [(p, SMEAR_UV, (0.5,) * 3) for p in _quad(0.47, 0.80, -0.05, 0.10, 1.82)], [], car=216
    )
    windscreen = _host_window((0, 3), 1.4, 0.3, 0.84, [ws_shard])
    windscreen.car = 216
    rear = _host_window((17, 22), 0.8, 0.2, -1.1, [rear_shard])
    rear.car = 216
    spotlight = glass.HostWindow(
        (0, 0), [(p, SMEAR_UV, (0.5,) * 3) for p in _quad(0.79, 0.94, 0.35, 0.50, 0.71)], [], car=302
    )
    monaco_ws = _host_window((0, 9), 1.6, 0.45, 0.65, [ws_shard])
    monaco_ws.car = 302

    glass.host_kinds([headlight_r, headlight_l, windscreen, rear])
    assert windscreen.kind == "front"
    assert rear.kind == "rear"
    assert headlight_r.kind == "rear" and headlight_l.kind == "rear"

    glass.host_kinds([spotlight, monaco_ws])
    assert monaco_ws.kind == "front"
    assert spotlight.kind == "rear"

    # Donors: windscreen is front-only (never offered to a rear window)
    donors = glass.Donors(windows=[headlight_r, headlight_l, windscreen, spotlight, monaco_ws])
    assert {(d.car, d.s9, d.kind) for d in donors.sets} == {
        (216, (0, 3), "front"),
        (302, (0, 9), "front"),
    }


def test_host_kinds_rejects_backward_facing_rear_and_keeps_forward_fallback():
    """A backward-facing centreline-spanning rear window (like vanilla 161 (2, 2),
    hardtop rear window at z in [-1.01, -0.79], normal (0, +0.675, -0.738)) stays
    kind="rear" even when it is the car's only interior glass; a genuine forward-facing
    overlay-free windscreen (normal.z > 0) stays kind="front", and if an interior has
    only one-sided forward-facing windows, host_kinds falls back to the frontmost of
    them (#855, #937)."""
    # 1. Vanilla car=161: sole interior glass is a raked backward-facing rear window
    #    z in [-1.008, -0.790], y in [0.281, 0.524] -> outward normal (0, +0.675, -0.738)
    rear_161_tris = [
        ((-0.454, 0.281, -1.008), (0.454, 0.281, -1.008), (0.454, 0.524, -0.790)),
        ((-0.454, 0.281, -1.008), (0.454, 0.524, -0.790), (-0.454, 0.524, -0.790)),
    ]
    w161 = glass.HostWindow((2, 2), [(p, SMEAR_UV, (0.5,) * 3) for p in rear_161_tris], [], car=161)
    assert w161._axes[2][2] < 0
    glass.host_kinds([w161])
    assert w161.kind == "rear"

    # 2. A genuine forward-facing overlay-free windscreen stays kind="front"
    ov0_ws = glass.HostWindow(
        (0, 6), [(p, SMEAR_UV, (0.5,) * 3) for p in _quad(-0.6, 0.6, 0.25, 0.60, 0.45)], [], car=999
    )
    rear_ov = _host_window(
        (0, 20), 0.8, 0.3, -1.5, [(((0.3, 0.2, -1.5), (0.28, 0.2, -1.5), (0.3, 0.18, -1.5)), SHARD_UV, (0.5,) * 3)]
    )
    rear_ov.car = 999
    glass.host_kinds([ov0_ws, rear_ov])
    assert ov0_ws.kind == "front" and rear_ov.kind == "rear"

    # 3. Fallback when no forward-facing non-sideways window spans x = 0
    only_a = glass.HostWindow((0, 1), [(p, SMEAR_UV, (0.5,) * 3) for p in _quad(0.1, 0.5, 0.2, 0.5, 0.8)], [])
    only_b = glass.HostWindow((0, 2), [(p, SMEAR_UV, (0.5,) * 3) for p in _quad(0.1, 0.5, 0.2, 0.5, -0.8)], [])
    glass.host_kinds([only_a, only_b])
    assert only_a.kind == "front" and only_b.kind == "rear"


def test_overlay_only_host_window_uses_exterior_for_classification_and_framing():
    """An overlay-only side window whose interior mesh is perpendicular crack/shard
    fins with `az > ax` (like vanilla Cobra 248 right wind-wing (0, 4)) classifies
    as sideways (`kind="side", side=-1`) and frames from its record's exterior pane
    instead of entering the rear donor pool (#856)."""
    # Right wind-wing exterior pane at x = -0.66, tilted slightly outward/up/forward
    ext_right = [
        ((-0.68, 0.40, -0.28), (-0.64, 0.40, -0.02), (-0.62, 0.68, -0.02)),
        ((-0.68, 0.40, -0.28), (-0.62, 0.68, -0.02), (-0.66, 0.68, -0.28)),
    ]
    # Perpendicular fins rooted on the right wind-wing whose projected area has az > ax
    fin_z = ((-0.67, 0.50, -0.06), (-0.63, 0.50, -0.06), (-0.63, 0.55, -0.06))
    fin_z2 = ((-0.67, 0.50, -0.06), (-0.63, 0.55, -0.06), (-0.67, 0.55, -0.06))
    fin_x = ((-0.66, 0.52, -0.08), (-0.66, 0.52, -0.05), (-0.66, 0.54, -0.05))
    overlay = [
        (fin_z, CRACK_UV, (0.5,) * 3),
        (fin_z2, SHARD_UV, (0.5,) * 3),
        (fin_x, SHARD_UV, (0.5,) * 3),
    ]
    ax, _, az = glass._projected_areas([t[0] for t in overlay])
    assert az > ax  # interior fins alone would misclassify as non-sideways ("rear")

    front = _host_window((0, 15), 1.2, 0.4, 0.0, [])
    front.car = 248
    right_wing = glass.HostWindow((0, 4), list(overlay), overlay, car=248, exterior=ext_right)
    glass.host_kinds([front, right_wing])

    assert (front.sideways, front.kind, front.side) == (False, "front", 0)
    assert (right_wing.sideways, right_wing.kind, right_wing.side) == (True, "side", -1)
    # Framed along -z from the exterior pane rather than the perpendicular fins
    assert abs(right_wing.frame[0][2]) > 0.9
    assert right_wing.frame[2][0] < -0.9

    ds = glass.donor_set(right_wing)
    assert ds is not None and (ds.kind, ds.side) == ("side", -1)

    # Identity placement onto own exterior glass drops 0 triangles
    ig_id = glass.InteriorGlass(host=[])
    assert len(ig_id._overlay(right_wing.glass, right_wing, b"\x00\x04\x00\x01")) == len(overlay)

    # A converted rear window does NOT pick 248 (0, 4); a matching right vent window does.
    donors = glass.Donors(windows=[front, right_wing], eye_z=-0.3)
    g = glass.InteriorGlass(host=donors)
    for pts in _quad(-0.3, 0.3, 0.4, 0.65, -0.8):
        g.add("glassR", pts, [(0.0, 0.0, -1.0)] * 3, [0.5] * 3, b"\x00\x16\x00\x01")
    for pts in ext_right:
        g.add("glassRF", pts, [(-1.0, 0.0, 0.0)] * 3, [0.5] * 3, b"\x00\x04\x00\x01")
    g.triangles()
    assert g.report["glassr/rear"].get("host_window") is None
    assert g.report["glassrf/side_front"]["host_window"] == [0, 4]
    assert g.report["glassrf/side_front"]["donor_rms_mm"] == 0.0


def test_build_host_window_filters_overlay_only_and_preserves_multi_window_records():
    """_build_host_window strips fore/aft edge strips on overlay-only windows, isolates
    one-sided overlay-only windows from opposite-side panes on shared (0, 0) records,
    keeps multi-window (0, 0) records with interior surface unaffected, and falls back
    when no exterior glass exists (#856)."""
    ext_right = [
        ((-0.68, 0.40, -0.28), (-0.64, 0.40, -0.02), (-0.62, 0.68, -0.02)),
        ((-0.68, 0.40, -0.28), (-0.62, 0.68, -0.02), (-0.66, 0.68, -0.28)),
    ]
    ext_left = [
        ((0.68, 0.40, -0.28), (0.64, 0.40, -0.02), (0.62, 0.68, -0.02)),
        ((0.68, 0.40, -0.28), (0.62, 0.68, -0.02), (0.66, 0.68, -0.28)),
    ]
    edge_strip = _quad(-0.68, -0.66, 0.40, 0.68, -0.02)
    fin_z = (((-0.67, 0.50, -0.06), (-0.63, 0.50, -0.06), (-0.63, 0.55, -0.06)), CRACK_UV, (0.5,) * 3)

    # 1. Overlay-only right wind-wing with pane + fore/aft edge strips on (0, 4)
    w_wing = glass._build_host_window((0, 4), [fin_z], ext_right + edge_strip, car=248)
    assert w_wing.sideways and w_wing.side == -1
    assert len(w_wing.exterior) == len(ext_right)

    # 2. One-sided overlay-only window on shared (0, 0) record holding both left and right panes
    w_shared = glass._build_host_window((0, 0), [fin_z], ext_right + ext_left, car=999)
    assert w_shared.sideways and w_shared.side == -1
    assert len(w_shared.exterior) == len(ext_right)

    # 3. Multi-window (0, 0) record WITH interior surface (rear window while (0, 0) exterior has side panes)
    rear_surf = [(p, SMEAR_UV, (0.5,) * 3) for p in _quad(-0.6, 0.6, 0.3, 0.6, -1.2)]
    rear_ov = [(((0.2, 0.4, -1.2), (0.22, 0.4, -1.2), (0.22, 0.42, -1.2)), SHARD_UV, (0.5,) * 3)]
    w_rear = glass._build_host_window((0, 0), rear_surf + rear_ov, ext_right + ext_left, car=221)
    assert not w_rear.sideways and w_rear.side == 0
    assert w_rear.exterior == []

    # 4. Overlay-only window with NO exterior glass (like 231 (0, 0) and 278 (7, 9))
    w_no_ext = glass._build_host_window((0, 0), [fin_z], [], car=231)
    assert not w_no_ext.sideways and w_no_ext.side == 0 and w_no_ext.exterior == []


def test_small_windscreen_omits_oversized_donor_and_keeps_surface():
    """A tiny aeroscreen whose unit-box normalized RMS move from every vanilla front
    donor exceeds 1.0 (e.g. NAP_Railton_33 at 0.305 x 0.139 m against car=183 at
    0.97 x 0.39 m) keeps its intact surface without grafting an oversized crack/shard
    overlay (#937)."""
    z = 1.0
    # Vanilla smallest front donor: car=183 (0.97 x 0.39 m, 0.3587 m2)
    shard = (((0.46, 0.37, z), (0.44, 0.37, z), (0.46, 0.35, z)), SHARD_UV, (0.5,) * 3)
    crack = (((0.46, 0.20, z), (0.42, 0.20, z), (0.42, 0.21, z)), CRACK_UV, (0.5,) * 3)
    donor_183 = _host_window((0, 5), 0.97, 0.39, z, [shard, crack])
    donor_183.car = 183

    # NAP_Railton_33 Brooklands aeroscreen: 0.305 x 0.139 m (~0.042 m2)
    donors = glass.Donors(windows=[donor_183])
    g = _windscreen(0.305, 0.139, 1.1, donors)
    pane = g.panes()["glassf/windscreen"]
    _, _, nrms = glass._mismatch_metrics(donors.sets[0], glass._Rim(pane))
    assert nrms > 1.0
    tris = g.triangles()
    assert [r for _, r in tris] == ["surface", "surface"]
    assert not donors.taken
    info = g.report["glassf/windscreen"]
    assert "host_window" not in info
    assert g._kind("glassf/windscreen") == ("front", 0)
    assert not g._behind_eye("glassf/windscreen")
    from dsfforza.build import port_batch

    assert port_batch.plain_glass({"cockpit": {"interior": {"glass_windows": g.report}}})


def test_framed_small_large_windscreens_and_side_rear_donor_fit():
    """Genuine framed windscreens (including small ones like MG_TA_38 0.90 x 0.24 m,
    BEN_Blower_31 1.03 x 0.31 m, PEE_P50_62 0.63 x 0.48 m, FIA_595SS_68 0.95 x 0.38 m)
    and large windscreens (2.50 x 1.40 m) fit within unit-box RMS <= 1.0 and take front
    donors; small side/rear panes within unit-box RMS <= 1.0 keep their donors while an
    ultra-thin rear slit (0.90 x 0.05 m against 0.64 x 0.12 m) omits its oversized rear
    donor (#937)."""
    z = 1.0
    f_shard = (((0.46, 0.37, z), (0.44, 0.37, z), (0.46, 0.35, z)), SHARD_UV, (0.5,) * 3)
    r_shard = (((0.25, 0.11, -z), (0.23, 0.11, -z), (0.25, 0.09, -z)), SHARD_UV, (0.5,) * 3)
    s_crack = (((0.8, 0.45, 0.10), (0.8, 0.45, 0.15), (0.8, 0.455, 0.15)), CRACK_UV, (0.5,) * 3)
    front_donor = _host_window((0, 5), 0.97, 0.39, z, [f_shard])
    front_donor.car = 183
    rear_front_dummy = _host_window((0, 5), 1.4, 0.7, z, [])
    rear_front_dummy.car = 210
    rear_donor = _host_window((0, 23), 0.64, 0.12, -z, [r_shard])
    rear_donor.car = 210
    side_donor = _side_window((10, 13), 0.8, 0.0, 0.25, [s_crack], car=129)

    for w, h in ((0.90, 0.24), (1.03, 0.31), (0.63, 0.48), (0.95, 0.38), (2.50, 1.40)):
        g = _windscreen(w, h, 1.1, [front_donor])
        layers = [r for _, r in g.triangles() if r != "surface"]
        assert layers == ["shard_bright"], (w, h)
        assert g.report["glassf/windscreen"]["donor_car"] == 183

    # Small rear (0.60 x 0.18 m) and small side (0.25 x 0.40 m) fit within unit-box RMS <= 1
    donors = glass.Donors(windows=[front_donor, rear_front_dummy, rear_donor, side_donor], eye_z=-0.2)
    g2 = glass.InteriorGlass(host=donors)
    for pts in _quad(-0.30, 0.30, 0.0, 0.18, -1.1):
        g2.add("glassR", pts, [(0.0, 0.0, -1.0)] * 3, [0.5] * 3, b"\x00\x17\x00\x01")
    _add_side(g2, "glassLF", 0.8, 0.0, 0.25)
    g2.triangles()
    assert g2.report["glassr/rear"]["donor_car"] == 210
    assert g2.report["glasslf/side_front"]["donor_car"] == 129

    # Ultra-thin 5 cm rear wind-stop slit (0.90 x 0.05 m) exceeds unit-box RMS > 1 against 0.64 x 0.12 m
    g3 = glass.InteriorGlass(host=glass.Donors(windows=[rear_front_dummy, rear_donor]))
    for pts in _quad(-0.45, 0.45, 0.0, 0.05, -1.1):
        g3.add("glassR", pts, [(0.0, 0.0, -1.0)] * 3, [0.5] * 3, b"\x00\x17\x00\x01")
    assert [r for _, r in g3.triangles()] == ["surface", "surface"]
    assert "host_window" not in g3.report["glassr/rear"]
