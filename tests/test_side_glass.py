"""The door and fixed quarter pane can be two islands in one Xbox draw (#1323)."""

import struct
from collections import Counter
from types import SimpleNamespace

import numpy as np

from dsfforza.convert.damage.assign_map import _AssignMap
from dsfforza.convert.damage.core import Box
from dsfforza.convert.damage.side_glass import _legacy_door_boxes, _owner, _panes, _projected_owner, bind_panes
from dsfforza.formats import upvh

BODY = (0, 0)
DOOR = (15, 18)
BOX = Box((0.7, -0.4, -1.0), (0.8, 0.3, 0.0))


def _quad(z):
    a, b, c, d = [(0.7, y, z + dz) for y, dz in [(0.4, -0.1), (0.4, 0.1), (0.7, -0.1), (0.7, 0.1)]]
    return np.array([[a, b, c], [c, b, d]])


def test_pane_uses_its_area_centroid_and_the_unpadded_door_skin():
    # Both panes cross the rear edge of the skin. One centre lies inside and
    # the other outside, even though the old trim margin covers both.
    for labels in ([BODY, DOOR], [DOOR, BODY]):
        assert _owner(_quad(-0.98), labels, {DOOR: BOX}, BODY) == DOOR
        assert _owner(_quad(-1.02), labels, {DOOR: BOX}, BODY) == BODY
        assert _owner(_quad(-0.98) * [-1, 1, 1], labels, {DOOR: BOX}, BODY) == BODY
        assert _owner(_quad(-0.98), labels, {}, BODY) == BODY


def test_subdividing_one_face_does_not_move_a_pane():
    first, second = _quad(-1.01)
    a, b, c = second
    centre = second.mean(axis=0)
    tris = np.array([first, [a, b, centre], [b, c, centre], [c, a, centre]])
    assert _owner(tris, [BODY, DOOR, DOOR, DOOR], {DOOR: BOX}, BODY) == BODY


def test_only_a_shared_drawn_edge_connects_two_triangles():
    pane = _quad(-0.7)
    # Split indices at a source seam still meet after DSF packs the positions.
    pane[1, :, 0] += 0.00001
    corner = _quad(-0.5) + [0, 0.3, 0]
    collapsed = pane[0, [0, 0, 1]]
    assert list(_panes(np.vstack((pane, corner, [collapsed])))) == [[0, 1], [2, 3], [4]]


def test_two_panes_in_one_section_keep_separate_owners_and_original_box_votes():
    pts = np.vstack((_quad(-0.5), _quad(-1.2), _quad(-1.6)[:1])).reshape(-1, 3)
    draw = SimpleNamespace(material="window", lod=2, tri_array=lambda: np.arange(12).reshape(-1, 3))
    badge = SimpleNamespace(material="badge", lod=2, tri_array=lambda: np.arange(12, 15).reshape(-1, 3))
    section = SimpleNamespace(name="lexanLR", subsections=[draw, badge])
    plan = SimpleNamespace(
        _host_free_mesh=True,
        _hf_panel_boxes={54: BOX},
        panels={DOOR: SimpleNamespace(role=54)},
        swinging={DOOR},
        chassis=BODY,
        place=SimpleNamespace(dy=0, dz=0),
        _get_placed_pool=lambda *_: (0, [None, pts]),
    )
    assignments = _AssignMap()
    sid = id(draw)
    for k, label in enumerate([DOOR, BODY, BODY, DOOR]):
        assignments[sid, k] = label
    assignments[id(badge), 0] = DOOR
    sections = {section.name: Counter({DOOR: 3, BODY: 2})}
    bind_panes(plan, [section], 2, {}, assignments, sections)
    assert [assignments[sid, k] for k in range(4)] == [DOOR, DOOR, BODY, BODY]
    assert assignments[id(badge), 0] == DOOR
    assert sections[section.name] == {DOOR: 3, BODY: 2}
    subset, members = assignments.subset({sid: id(section)})
    assert subset.box_votes[sid][DOOR].tolist() == [0, 3]
    assert subset.box_votes[sid][BODY].tolist() == [1, 2]
    assert set(members) == {DOOR, BODY}


def test_coarse_mesh_can_lose_all_front_door_votes_even_with_a_front_shut_line():
    rear = (19, 22)
    boxes = {rear: Box((0.7, -0.4, -2.0), (0.8, 0.3, -1.0)), DOOR: BOX}
    assert _owner(_quad(-0.7), [BODY, rear], boxes, BODY) == DOOR
    assert _owner(_quad(-0.7), [BODY, BODY], boxes, BODY) == BODY
    assert _owner(_quad(-0.7) * [-1, 1, 1], [BODY, rear], boxes, BODY) == BODY


def test_projected_glass_needs_one_owner_on_this_side():
    main, quarter = _quad(-0.5), _quad(-0.8)
    opposite = main * [-1, 1, 1]
    # Opposite winding and a change in depth do not move the opening.
    fine = [(main[:, ::-1] + [0.02, 0, 0], DOOR), (quarter, BODY), (opposite, BODY)]
    assert _projected_owner(main, fine) == DOOR
    assert _projected_owner(quarter, fine) == BODY
    assert _projected_owner(main, [(opposite, BODY)]) is None
    assert _projected_owner(main + [0, 0.4, 0], fine) is None
    assert _projected_owner(np.vstack((main, quarter)), fine) is None
    assert _projected_owner(main, [*fine, (main, BODY)]) is None
    assert _projected_owner(main[:, [0, 0, 1]], fine) is None


def test_coarse_unanimous_panes_follow_finest_glass_across_sections():
    # Like the ix20, both lights start entirely on the front door. The main
    # pane and its frit belong to the rear door, the quarter to the chassis.
    front = (9, 10)
    plan = _lid_glass_plan({BODY: 38, DOOR: 54, front: 31})
    plan._hf_panel_boxes = {54: BOX}
    plan.swinging = {DOOR}
    main, quarter = _quad(-0.5), _quad(-1.2)
    fine = _section_from_tris("glassLM", [("window", np.vstack((quarter, main)))])
    coarse = _section_from_tris(
        "glassLR", [("window", np.vstack((main, quarter))), ("black_glass", np.vstack((_quad(-0.3), _quad(0.4))))]
    )
    for sub in coarse.subsections:
        sub.lod = 5
    sections = [fine, coarse]
    base = _AssignMap()
    for i, pair in enumerate([BODY, BODY, DOOR, DOOR]):
        base[id(fine.subsections[0]), i] = pair
    plan._assign[id(sections), 1] = base
    glass, frit = map(id, coarse.subsections)
    assigned = _AssignMap()
    for sid in (glass, frit):
        assigned.set_sub_uniform(sid, front, 4)
    counts = {coarse.name: Counter({front: 8})}
    bind_panes(plan, sections, 5, {}, assigned, counts, finest=1)
    assert [assigned[glass, k] for k in range(4)] == [DOOR, DOOR, BODY, BODY]
    assert [assigned[frit, k] for k in range(4)] == [DOOR, DOOR, front, front]
    assert counts[coarse.name] == {DOOR: 4, BODY: 2, front: 2}
    for sid in (glass, frit):
        assert assigned.box_votes[sid][front].tolist() == [0, 1, 2, 3]


def test_opaque_back_sheet_follows_the_window_surround_across_lods():
    plan = _lid_glass_plan({BODY: 38, DOOR: 54})
    plan._hf_panel_boxes = {54: BOX}
    plan.swinging = {DOOR}
    clear, border = _quad(-0.5), _quad(-0.3)
    fine = _section_from_tris("lexanLR", [("window", clear), ("black_glass", border)])
    coarse = _section_from_tris("lexanLR", [("black_glass", border - [0.002, 0, 0])])
    sub = coarse.subsections[0]
    sub.lod = 5
    sections = [fine, coarse]
    base = _AssignMap()
    for draw in fine.subsections:
        base.set_sub_uniform(id(draw), DOOR, 2)
    plan._assign[id(sections), 1] = base
    for swinging in (set(), {DOOR}):
        plan.swinging = swinging
        assigned = _AssignMap()
        assigned.set_sub_uniform(id(sub), BODY, 2)
        counts = {coarse.name: Counter({BODY: 2})}
        bind_panes(plan, sections, 5, {}, assigned, counts, finest=1)
        assert counts[coarse.name] == {DOOR if swinging else BODY: 2}


def _resolve(draws):
    plan = SimpleNamespace(
        _host_free_mesh=True,
        _hf_panel_boxes={31: BOX},
        panels={DOOR: SimpleNamespace(role=31)},
        swinging={DOOR},
        chassis=BODY,
        place=SimpleNamespace(dy=0, dz=0),
        _get_placed_pool=lambda _, sub, *_args: (0, [None, sub.points]),
    )
    sections, counts, assignments, subs = {}, {}, _AssignMap(), []
    for name, material, tris, labels in draws:
        n = len(tris)
        sub = SimpleNamespace(
            material=material,
            lod=1,
            points=tris.reshape(-1, 3),
            tri_array=lambda n=n: np.arange(n * 3).reshape(-1, 3),
        )
        subs.append(sub)
        sections.setdefault(name, SimpleNamespace(name=name, subsections=[])).subsections.append(sub)
        for k, pair in enumerate(labels):
            assignments[id(sub), k] = pair
        counts.setdefault(name, Counter()).update(labels)
    bind_panes(plan, list(sections.values()), 1, {}, assignments, counts)
    for name, section in sections.items():
        assert counts[name] == Counter(
            assignments[id(sub), k] for sub in section.subsections for k in range(len(sub.tri_array()))
        )
    return [[assignments[id(sub), k] for k in range(len(sub.tri_array()))] for sub in subs]


def test_overhanging_quarter_light_and_main_pane_in_any_section_order():
    primary = ("glassLF", "window", _quad(-0.5), [DOOR, DOOR])
    quarter = _quad(-0.98)
    quarter[:, :, 1] *= 0.5
    insert = ("glassLR", "window", quarter, [BODY, DOOR])
    assert _resolve([insert, primary]) == [[BODY, BODY], [DOOR, DOOR]]
    assert _resolve([primary, insert]) == [[DOOR, DOOR], [BODY, BODY]]
    # The finest door still fits the main window when a coarse LOD loses
    # its shut line. Preserve unanimous votes and still recognise the insert.
    fixed = (*primary[:3], [BODY, BODY])
    assert _resolve([insert, fixed]) == [[BODY, BODY], [BODY, BODY]]
    # A whole insert inside the door also moves. A separate smaller
    # insert alone cannot displace the main pane when that overhangs.
    inside = ("glassLF", "window", quarter + [0, 0, 0.15], [BODY, DOOR])
    assert _resolve([primary, inside]) == [[DOOR, DOOR], [DOOR, DOOR]]
    assert _resolve([inside, ("glassLF", "window", _quad(-0.04), [BODY, DOOR])]) == [[DOOR, DOOR], [DOOR, DOOR]]


def test_only_frit_connected_to_a_glass_edge_follows_the_clear_pane():
    clear = _quad(-0.5)
    adjacent = _quad(-0.3)
    isolated = _quad(-1.5)
    for material in ("black_glass", "black_glass_breakable"):
        result = _resolve(
            [
                ("lexanLF", "window", clear, [DOOR, DOOR]),
                ("lexanLF", material, np.vstack((adjacent, isolated)), [BODY, BODY, BODY, DOOR]),
                ("lexanLF", "badge", np.vstack((adjacent, isolated)), [BODY, BODY, BODY, BODY]),
            ]
        )
        # Edge-connected frit and trim follow the clear pane onto DOOR; disconnected
        # opaque inserts and trim outside the door stay on BODY (#1323, #1330, #1379).
        assert result == [[DOOR, DOOR], [DOOR, DOOR, BODY, BODY], [DOOR, DOOR, BODY, BODY]]


def test_disconnected_opaque_blanking_panel_unifies_on_chassis():
    """A solid opaque rear-quarter insert with no clear pane (e.g. 599XX, TT R,
    Skyline) unifies on chassis when its centroid lies outside the door skin (#1330)."""
    # Door BOX is z in [-1.0, 0.0]; blanking panel spans [-1.2, -0.95], centroid -1.075.
    a, b, c, d = [(0.7, y, z) for y, z in [(0.4, -1.2), (0.4, -0.95), (0.7, -1.2), (0.7, -0.95)]]
    panel = np.array([[a, b, c], [c, b, d]])
    for material in ("black_glass", "black_glass_breakable"):
        assert _resolve([("lexanLR", material, panel, [BODY, DOOR])]) == [[BODY, BODY]]


def test_disconnected_opaque_door_window_surround_stays_on_door():
    """A disconnected opaque inner surround (e.g. Mazda 787B) whose border matches
    the door's own clear+frit window assembly stays on the door in any order, even
    when the border extends slightly past the painted door skin (#1330)."""

    # Door BOX is z in [-1.0, 0.0].
    # Main door window: clear pane wholly inside BOX [-0.9, -0.1], attached outer frit
    # extends 2 mm past BOX.lo[2] to -1.002.
    def _strip(x, z0, z1):
        p0, p1, p2, p3 = (x, 0.4, z0), (x, 0.4, z1), (x, 0.7, z0), (x, 0.7, z1)
        return np.array([[p0, p1, p2], [p2, p1, p3]])

    clear = _strip(0.70, -0.90, -0.10)
    outer_frit = _strip(0.70, -1.002, -0.90)  # shares packed edge at z=-0.90 with clear
    inner_surround = _strip(0.698, -1.001, -0.10)  # disconnected 2 mm inward back face

    for material in ("black_glass", "black_glass_breakable"):
        outer = [("lexanLF", "window", clear, [DOOR, DOOR]), ("lexanLF", material, outer_frit, [DOOR, DOOR])]
        inner = ("lexanLF", material, inner_surround, [BODY, DOOR])
        assert _resolve([*outer, inner]) == [[DOOR, DOOR], [DOOR, DOOR], [DOOR, DOOR]]
        assert _resolve([inner, *outer]) == [[DOOR, DOOR], [DOOR, DOOR], [DOOR, DOOR]]


def test_disconnected_opaque_overhanging_quarter_light_stays_on_chassis():
    """An opaque-only insert that overhangs beyond both the door skin and the door's
    supported clear+frit glazing assembly still stays fixed on chassis (#1330)."""
    primary = ("glassLF", "window", _quad(-0.5), [DOOR, DOOR])
    quarter = _quad(-0.98)
    quarter[:, :, 1] *= 0.5
    for material in ("black_glass", "black_glass_breakable"):
        insert = ("glassLR", material, quarter, [BODY, DOOR])
        assert _resolve([insert, primary]) == [[BODY, BODY], [DOOR, DOOR]]
        assert _resolve([primary, insert]) == [[DOOR, DOOR], [BODY, BODY]]


def test_opaque_only_insert_does_not_displace_clear_pane_or_change_unanimous():
    """Opaque-only components do not count as door main-pane support against clear
    panes, and unanimous opaque inserts keep their existing owner (#1330)."""
    # Large unanimous opaque piece inside door does not push an overhanging clear pane
    # onto chassis when no clear main pane sits on the door.
    big_opaque = _quad(-0.5)
    big_opaque[:, :, 1] *= 2.0
    clear_overhang = _quad(-0.98)
    clear_overhang[:, :, 1] *= 0.25
    assert _resolve(
        [
            ("glassLF", "black_glass", big_opaque, [DOOR, DOOR]),
            ("glassLR", "window", clear_overhang, [BODY, DOOR]),
        ]
    ) == [[DOOR, DOOR], [DOOR, DOOR]]
    # Unanimous opaque insert outside the door stays untouched.
    unanimous = _quad(-1.5)
    assert _resolve(
        [("glassLF", "window", _quad(-0.5), [BODY, DOOR]), ("glassLR", "black_glass", unanimous, [DOOR, DOOR])]
    ) == [
        [DOOR, DOOR],
        [DOOR, DOOR],
    ]


def _section_from_tris(name: str, draws: list[tuple[str, np.ndarray]]):
    """Build a Forza-space carbin.Section (DSF x=-fx, y=fy, z=-fz) from DSF-space triangles."""
    from dsfforza.formats import carbin

    verts, subs, index_by_pos = [], [], {}
    for material, tris in draws:
        idx = []
        for tri in tris:
            for x, y, z in tri:
                pos = (-float(x), float(y), -float(z))
                vid = index_by_pos.get(pos)
                if vid is None:
                    vid = len(verts)
                    index_by_pos[pos] = vid
                    verts.append(carbin.Vertex(pos, (0.5, 0.5), (0.0, 0.0), (0.0, 1.0, 0.0)))
                idx.append(vid)
        subs.append(carbin.SubSection(material, 1, 4, (0.0, 1.0, 0.0, 1.0), idx))
    return carbin.Section(name, (0, 0, 0), (0, 0, 0), (1, 1, 1), verts, [], subs)


def test_roof_glazing_stays_on_chassis_while_side_door_glass_follows_doors():
    """Sunroof perimeter bevels, opaque borders and latches in glassT/lexanT stay on the
    chassis even inside swinging front doors' Z-span, while genuine side door glass (including
    sloped/curved panes) keeps binding to the opening doors (#1328)."""
    from dsfforza.convert import damage

    door_l, door_r = (9, 10), (7, 8)
    plan = object.__new__(damage.DamagePlan)
    plan.panels = {
        BODY: damage.Panel(BODY, [], None, 38),
        door_l: damage.Panel(door_l, [], None, 31),
        door_r: damage.Panel(door_r, [], None, 32),
    }
    plan.chassis = BODY
    plan.swinging = {door_l, door_r}
    plan.drawn = set()
    plan._assign, plan._members, plan.report = {}, {}, {}
    plan._host_cache = plan.independent = None
    plan._host_free_mesh = True
    plan._hf_panel_boxes = {
        31: Box((0.72, -0.3, -0.55), (0.85, 0.15, 0.65)),
        32: Box((-0.85, -0.3, -0.55), (-0.72, 0.15, 0.65)),
    }
    plan.place = SimpleNamespace(dy=0.0, dz=0.0)
    box = Box((-0.9, -0.4, -2.0), (0.9, 0.6, 2.0))
    pts = [(0.8, -0.1, 0.0), (-0.8, -0.1, 0.0), (0.0, 0.5, 0.0)]
    pairs = [door_l, door_r, BODY]
    f = damage.HostField(pts, [(0.0, 0.0, 0.0)] * 3, pairs, box)
    for p in pairs:
        ns = [i for i, q in enumerate(pairs) if q == p]
        f.by_pair[p] = damage.Grid([f.normalise(pts[i]) for i in ns], ns)
    f.all_grid = damage.Grid([f.normalise(pt) for pt in pts], [0, 1, 2])
    plan.full_field = plan.ext_field = f
    plan.forza_box = box
    plan.opts = damage.DamageOptions()

    # Body door skins (shared vertices per door so part_spans covers each door's full Z span).
    door_skin_l = np.array(
        [
            [[0.80, -0.20, -0.55], [0.80, -0.20, -0.50], [0.80, 0.15, -0.55]],
            [[0.80, 0.15, -0.55], [0.80, -0.20, -0.50], [0.80, 0.15, -0.50]],
            [[0.80, -0.20, -0.50], [0.80, -0.20, 0.60], [0.80, 0.15, -0.50]],
            [[0.80, 0.15, -0.50], [0.80, -0.20, 0.60], [0.80, 0.15, 0.60]],
            [[0.80, -0.20, 0.60], [0.80, -0.20, 0.65], [0.80, 0.15, 0.60]],
            [[0.80, 0.15, 0.60], [0.80, -0.20, 0.65], [0.80, 0.15, 0.65]],
        ]
    )
    door_skin_r = door_skin_l * [-1.0, 1.0, 1.0]
    body_sec = _section_from_tris("body", [("body", np.vstack((door_skin_l, door_skin_r)))])

    # Sunroof with flat upward top + steep sideways perimeter bevels (|nx|=1) + border + latch,
    # all strictly inside the front doors' Z-span [-0.50, 0.60].
    roof_flat = np.array(
        [
            [[-0.40, 0.52, -0.40], [0.40, 0.52, -0.40], [0.40, 0.52, 0.10]],
            [[-0.40, 0.52, -0.40], [0.40, 0.52, 0.10], [-0.40, 0.52, 0.10]],
        ]
    )
    bevel_l = np.array([[[0.40, 0.49, -0.40], [0.40, 0.49, 0.10], [0.40, 0.52, 0.10]]])
    bevel_r = bevel_l * [-1.0, 1.0, 1.0]
    latch_l = np.array([[[0.30, 0.51, -0.02], [0.30, 0.51, 0.01], [0.30, 0.53, 0.01]]])
    glass_t = _section_from_tris(
        "glassT",
        [
            ("window", np.vstack((roof_flat, bevel_l, bevel_r))),
            ("black_glass", np.vstack((bevel_l, bevel_r))),
            ("misc", latch_l),
        ],
    )
    lexan_t = _section_from_tris("lexanT", [("window", np.vstack((roof_flat, bevel_l, bevel_r)))])

    # Genuine sloped side door windows (|nx| ~ 0.6, ny ~ 0.8: curved/gullwing door glass).
    side_l = np.array(
        [
            [[0.70, 0.15, -0.35], [0.70, 0.15, 0.45], [0.54, 0.35, -0.35]],
            [[0.54, 0.35, -0.35], [0.70, 0.15, 0.45], [0.54, 0.35, 0.45]],
        ]
    )
    side_r = side_l * [-1.0, 1.0, 1.0]
    glass_lf = _section_from_tris("glassLF", [("window", side_l)])
    glass_rf = _section_from_tris("glassRF", [("window", side_r)])

    def _nearest(points, allowed, *_args):
        out_p = []
        for x, y, _z in points:
            if y < 0.25 and x > 0.5 and door_l in allowed:
                out_p.append(door_l)
            elif y < 0.25 and x < -0.5 and door_r in allowed:
                out_p.append(door_r)
            else:
                out_p.append(BODY)
        return out_p

    plan._nearest_pairs = _nearest
    sections = [body_sec, glass_t, lexan_t, glass_lf, glass_rf]
    plan.car = SimpleNamespace(body=sections, scene=None)

    assigned = plan.assignment(sections, 1)
    for roof in (glass_t, lexan_t):
        for sub in roof.subsections:
            got = [assigned[id(sub), k] for k in range(len(sub.tri_array()))]
            assert got == [BODY] * len(got), (roof.name, sub.material, got)
    assert [assigned[id(glass_lf.subsections[0]), k] for k in range(2)] == [door_l, door_l]
    assert [assigned[id(glass_rf.subsections[0]), k] for k in range(2)] == [door_r, door_r]

    # An explicit independent panel binding on glassT still wins over the fixed chassis default.
    custom = (18, 22)
    plan._assign.clear()
    plan._members.clear()
    plan.panels[custom] = damage.Panel(custom, [], None, 0)
    plan.independent = SimpleNamespace(sections={"glassT": custom}, groups={}, reserved_owners=())
    assigned_ind = plan.assignment(sections, 1)
    for sub in glass_t.subsections:
        got = [assigned_ind[id(sub), k] for k in range(len(sub.tri_array()))]
        assert got == [custom] * len(got)


def _flat_quad(x0, x1, y, z0, z1):
    a, b, c, d = (x0, y, z0), (x1, y, z0), (x0, y, z1), (x1, y, z1)
    return np.array([[a, b, c], [c, b, d]])


def _lid_glass_plan(panels, *, host_free: bool = True):
    from dsfforza.convert import damage

    plan = object.__new__(damage.DamagePlan)
    plan.panels = {pair: damage.Panel(pair, [], None, role) for pair, role in panels.items()}
    plan.chassis = BODY
    plan.swinging = set()
    plan.drawn = set()
    plan._assign, plan._members, plan.report = {}, {}, {}
    plan._host_cache = plan.independent = None
    plan._host_free_mesh = host_free
    plan._hf_panel_boxes = {}
    plan.place = SimpleNamespace(dy=0.0, dz=0.0)
    box = Box((-1.0, -0.4, -2.0), (1.0, 1.0, 2.0))
    pairs = list(panels)
    pts = [(0.0, 0.5, 0.0)] * len(pairs)
    f = damage.HostField(pts, [(0.0, 0.0, 0.0)] * len(pairs), pairs, box)
    for i, pair in enumerate(pairs):
        f.by_pair[pair] = damage.Grid([f.normalise(pts[i])], [i])
    f.all_grid = damage.Grid([f.normalise(pt) for pt in pts], list(range(len(pairs))))
    plan.full_field = plan.ext_field = f
    plan.forza_box = box
    plan.opts = damage.DamageOptions()
    plan._nearest_pairs = lambda points, *_args: [BODY] * len(points)
    return plan


def _donor_record(slot=DOOR[0], hinge=0, mask=0xFFFF, flags=None):
    raw = bytearray(upvh.RECORD_SIZE)
    if flags is None:
        flags = upvh.record_flags(1, hinge_axis_bits=upvh.HINGE_AXIS_BITS["+Y"])
    struct.pack_into("<I", raw, 0x10, flags)
    struct.pack_into("<H", raw, 0x32, mask)
    return SimpleNamespace(slot=slot, hinge=hinge, raw=raw)


def test_donor_skin_needs_a_swinging_visible_hinged_door():
    plan = _lid_glass_plan({BODY: 38, DOOR: 52}, host_free=False)
    plan.place.dz = 0.25
    skin = _quad(-0.5)
    trim = _quad(-1.2) * [1, 0.5, 1]
    body = _section_from_tris("body", [("body", np.vstack((skin, trim)))])
    assigned = _AssignMap()
    assigned.set_sub_uniform(id(body.subsections[0]), DOOR, 4)
    panel = plan.panels[DOOR]
    panel.records = [_donor_record()]
    assert not _legacy_door_boxes(plan, [body], 1, {}, assigned)
    plan.swinging = {DOOR}
    box = _legacy_door_boxes(plan, [body], 1, {}, assigned)[DOOR]
    np.testing.assert_allclose([box.lo[2], box.hi[2]], [-0.35, -0.15])
    for record in (
        _donor_record(slot=0),
        _donor_record(hinge=-1),
        _donor_record(mask=0),
        _donor_record(flags=upvh.FLAG_CAN_OPEN),
        _donor_record(flags=upvh.FLAG_HINGE_AXIS_MASK),
    ):
        panel.records = [record]
        assert not _legacy_door_boxes(plan, [body], 1, {}, assigned)


def test_donor_panes_follow_finest_shut_line_and_leave_hinge_votes_intact():
    plan = _lid_glass_plan({BODY: 38, DOOR: 54}, host_free=False)
    plan.panels[DOOR].records = [_donor_record()]
    # The two door faces span [-1, 0] but their centroids only span
    # [-2/3, -1/3]. One main-pane triangle misses the padded span.
    skin = _quad(0) * [1, 1, 5] - [0, 0.7, 0.5]
    body = _section_from_tris("body", [("body", skin)])
    panes = np.vstack((_quad(-0.7), _quad(-1.1)))
    glass = _section_from_tris("glassLR", [("window", panes), ("window", panes)])
    fine, coarse = glass.subsections
    coarse.lod = 3
    sections = [body, glass]
    plan.car = SimpleNamespace(body=sections, scene=None)
    plan._nearest_pairs = lambda points, *_args: [DOOR if y < 0 else BODY for _, y, _ in points]
    # Requesting the coarse LOD first must still resolve the finest skin.
    coarse_map = plan.assignment(sections, 3)
    assigned = plan.assignment(sections, 1)
    assert plan.swinging == {DOOR}
    assert [assigned[id(fine), k] for k in range(4)] == [DOOR, DOOR, BODY, BODY]
    assert assigned.box_votes[id(fine)][DOOR].tolist() == [1]
    assert [coarse_map[id(coarse), k] for k in range(4)] == [DOOR, DOOR, BODY, BODY]
    assert coarse_map.box_votes[id(coarse)][BODY].tolist() == [0, 1, 2, 3]


def test_hingeless_donor_slot_cannot_take_a_split_pane():
    # Vandura 200 has a side-door slot but no hinge. A donor patch can
    # still win a Forza shut line and supply trim votes for that slot.
    held = (9, 10)
    plan = _lid_glass_plan({BODY: 38, DOOR: 53, held: 32}, host_free=False)
    plan.panels[DOOR].records = [_donor_record(hinge=-1)]
    plan.swinging = {DOOR}
    glass = _section_from_tris("glassRF", [("window", _quad(-0.5) * [-1, 1, 1])])
    sid = id(glass.subsections[0])
    for other in (BODY, held):
        assigned = _AssignMap()
        assigned[sid, 0], assigned[sid, 1] = DOOR, other
        counts = {glass.name: Counter([DOOR, other])}
        bind_panes(plan, [glass], 1, {}, assigned, counts, finest=1)
        assert counts[glass.name] == {BODY: 2}
        assert assigned.box_votes[sid][DOOR].tolist() == [0]


def test_lid_embedded_glass_t_binds_to_hood_and_trunk_while_shared_and_roof_stay_chassis():
    """`glassT`/`lexanT` components sharing packed 4096-grid edges solely with an opening lid
    (`hood*` role 4 or `trunk*` role 5) bind to that lid in both host-free and donor-host modes,
    while roof glazing and cabin windows that also share edges with `body`/`interior` stay on
    chassis 38 (#1342)."""
    from dsfforza.convert.forza2dsf.vertices import interior_glass_skin

    bonnet = (3, 4)
    boot = (5, 6)
    # Hood surrounds a supercharger window cutout along shared edge z = 1.0.
    hood_tris = _flat_quad(-0.2, 0.2, 0.7, 0.6, 1.0)
    hood_win = _flat_quad(-0.2, 0.2, 0.7, 1.0, 1.4)
    # Roof sunroof sits on body along shared edge z = 0.0 (no lid edges).
    roof_body = _flat_quad(-0.4, 0.4, 1.0, -0.4, 0.0)
    roof_win = _flat_quad(-0.4, 0.4, 1.0, 0.0, 0.3)
    # Rear cabin window shares z = -0.8 with trunk AND z = -0.4 with body (Agera-like).
    trunk_tris = _flat_quad(-0.2, 0.2, 0.8, -1.2, -0.8)
    rear_win = _flat_quad(-0.2, 0.2, 0.8, -0.8, -0.4)
    bulkhead_body = _flat_quad(-0.2, 0.2, 0.8, -0.4, -0.2)
    # Pure trunk-embedded window shares z = -1.2 solely with trunk.
    trunk_only_win = _flat_quad(-0.2, 0.2, 0.8, -1.6, -1.2)

    hood_sec = _section_from_tris("hooda", [("body", hood_tris)])
    trunk_sec = _section_from_tris("trunk", [("body", trunk_tris)])
    body_sec = _section_from_tris("body", [("body", np.vstack((roof_body, bulkhead_body)))])
    # Single glassT section holding a hood-embedded pane, a roof pane, and a trunk+body cabin pane.
    glass_t = _section_from_tris("glassT", [("glass", np.vstack((hood_win, roof_win, rear_win)))])
    lexan_t = _section_from_tris("lexanT", [("glass", trunk_only_win)])
    sections = [body_sec, hood_sec, trunk_sec, glass_t, lexan_t]

    for host_free in (True, False):
        plan = _lid_glass_plan({BODY: 38, bonnet: 4, boot: 5}, host_free=host_free)
        plan.car = SimpleNamespace(body=sections, scene=None)
        assigned = plan.assignment(sections, 1)
        gt_sub = glass_t.subsections[0]
        lt_sub = lexan_t.subsections[0]
        # tris 0..1: hood window -> bonnet; 2..3: roof -> chassis; 4..5: trunk+body -> chassis.
        assert [assigned[id(gt_sub), k] for k in range(6)] == [bonnet, bonnet, BODY, BODY, BODY, BODY]
        assert [assigned[id(lt_sub), k] for k in range(2)] == [boot, boot]
        # Original chassis box_votes are preserved on rebound subsections.
        assert assigned.box_votes[id(gt_sub)][BODY].tolist() == [0, 1, 2, 3, 4, 5]
        # DriverEye interior_glass_skin automatically picks up the lid binding.
        skin = interior_glass_skin(
            plan, SimpleNamespace(body=[body_sec, hood_sec, lexan_t]), SimpleNamespace(lods={4: 1})
        )
        assert skin["lexanT"] == bytes((*boot, 0, 1))

    # A hood falling back to non-opening front structure (role 37) must not capture glassT.
    front_struct = (2, 3)
    plan_no_bonnet = _lid_glass_plan({BODY: 38, front_struct: 37}, host_free=False)
    hood_only_gt = _section_from_tris("glassT", [("glass", hood_win)])
    secs_no_bonnet = [body_sec, hood_sec, hood_only_gt]
    plan_no_bonnet.car = SimpleNamespace(body=secs_no_bonnet, scene=None)
    assigned_nb = plan_no_bonnet.assignment(secs_no_bonnet, 1)
    assert [assigned_nb[id(hood_only_gt.subsections[0]), k] for k in range(2)] == [BODY, BODY]

    # An explicit independent binding on glassT wins over bind_lid_glass.
    custom = (18, 22)
    plan_ind = _lid_glass_plan({BODY: 38, bonnet: 4, custom: 0}, host_free=True)
    plan_ind.independent = SimpleNamespace(sections={"glassT": custom}, groups={}, reserved_owners=())
    plan_ind.car = SimpleNamespace(body=secs_no_bonnet, scene=None)
    assigned_ind = plan_ind.assignment(secs_no_bonnet, 1)
    assert [assigned_ind[id(hood_only_gt.subsections[0]), k] for k in range(2)] == [custom, custom]


def test_edge_connected_side_trim_follows_its_glazing_pane_including_chassis_deflectors():
    """Connected non-glass trim in a side-glass section follows its edge-connected
    clear glazing pane — moving door bezels onto DOOR and keeping fixed cowl deflector
    bezels (like SLR Stirling Moss) on BODY even inside the door Z-box (#1379)."""
    pane = _quad(-0.5)
    bezel = _quad(-0.3)  # shares packed edge at z=-0.4 with pane, wholly inside door BOX [-1, 0]
    # Split bezel and unanimous-BODY bezel around a DOOR pane both move to DOOR.
    assert _resolve([("glassLF", "window", pane, [DOOR, DOOR]), ("glassLF", "chrome_2", bezel, [BODY, DOOR])]) == [
        [DOOR, DOOR],
        [DOOR, DOOR],
    ]
    assert _resolve([("glassLF", "window", pane, [DOOR, DOOR]), ("glassLF", "chrome_2", bezel, [BODY, BODY])]) == [
        [DOOR, DOOR],
        [DOOR, DOOR],
    ]
    # Fixed cowl deflector pane on BODY keeps its edge-connected chrome bezel on BODY
    # even though both lie inside the door's Z-span [-1, 0].
    assert _resolve([("lexanLF", "window", pane, [BODY, BODY]), ("lexanLF", "chrome", bezel, [DOOR, BODY])]) == [
        [BODY, BODY],
        [BODY, BODY],
    ]


def test_projected_side_trim_follows_overlapped_glazing_pane_without_shared_edges():
    """Disconnected side-glass trim (latches, scoops, weatherstrips) projects along X
    onto the resolved clear glazing pane — moving door latches onto DOOR and keeping
    fixed quarter-window trim (e.g. California / 911 GT3 Cup) on BODY even inside the
    door Z-box (#1379)."""
    # Offset in X by 5 mm so there are no shared packed edges, strictly overlapping in YZ.
    pane = _quad(-0.5)
    latch = _quad(-0.5) * [1, 0.5, 1] + [0.005, 0.25, 0]
    latch[:, :, 2] = -0.5 + (latch[:, :, 2] + 0.5) * 0.5
    # Door latch: both split and unanimous-BODY move to DOOR.
    assert _resolve([("glassLF", "window", pane, [DOOR, DOOR]), ("glassLF", "chrome", latch, [BODY, DOOR])]) == [
        [DOOR, DOOR],
        [DOOR, DOOR],
    ]
    assert _resolve([("glassLF", "window", pane, [DOOR, DOOR]), ("glassLF", "chrome", latch, [BODY, BODY])]) == [
        [DOOR, DOOR],
        [DOOR, DOOR],
    ]
    # Fixed quarter-window weatherstrip overlapping a BODY pane inside door Z-box stays BODY.
    assert _resolve([("glassLR", "window", pane, [BODY, BODY]), ("glassLR", "plastic2", latch, [BODY, DOOR])]) == [
        [BODY, BODY],
        [BODY, BODY],
    ]
    assert _resolve([("glassLR", "window", pane, [BODY, BODY]), ("glassLR", "black", latch, [DOOR, DOOR])]) == [
        [BODY, BODY],
        [BODY, BODY],
    ]


def test_trim_prefers_clear_glazing_over_stray_opaque_strip_and_resolves_fasteners_on_bezel():
    """Trim projecting onto a DOOR clear assembly follows DOOR even if it touches a stray
    unanimous-BODY opaque-only strip (787B pattern), and disconnected fasteners projecting
    onto a resolved bezel follow that bezel even past the door skin box (B09 pattern) (#1379)."""
    clear = _quad(-0.5)
    # Stray opaque-only strip sitting at the top edge of clear (disconnected from clear,
    # unanimous BODY), sharing an edge with the bezel trim.
    stray_opaque = _quad(-0.3) + [0.005, 0, 0]
    bezel = _quad(-0.5) + [0.005, 0, 0]  # shares z=-0.4 edge with stray_opaque, projects onto clear
    assert _resolve(
        [
            ("lexanLF", "window", clear, [DOOR, DOOR]),
            ("lexanLF", "black_glass", stray_opaque, [BODY, BODY]),
            ("lexanLF", "matte_colors", bezel, [BODY, DOOR]),
        ]
    ) == [[DOOR, DOOR], [BODY, BODY], [DOOR, DOOR]]

    # Bezel extends past BOX.hi[2] = 0.0 (e.g. z in [-0.4, +0.2]) and shares edge at z=-0.4
    # with DOOR clear pane; disconnected bolt sits on the bezel at z in [0.05, 0.15] (> BOX.hi[2]).
    a, b, c, d = [(0.7, y, z) for y, z in [(0.4, -0.4), (0.4, 0.2), (0.7, -0.4), (0.7, 0.2)]]
    long_bezel = np.array([[a, b, c], [c, b, d]])
    ba, bb, bc, bd = [(0.705, y, z) for y, z in [(0.5, 0.05), (0.5, 0.15), (0.6, 0.05), (0.6, 0.15)]]
    bolt = np.array([[ba, bb, bc], [bc, bb, bd]])
    assert _resolve(
        [
            ("lexanLF", "window", clear, [DOOR, DOOR]),
            ("lexanLF", "matte_colors", long_bezel, [BODY, DOOR]),
            ("lexanLF", "misc", bolt, [BODY, DOOR]),
        ]
    ) == [[DOOR, DOOR], [DOOR, DOOR], [DOOR, DOOR]]


def test_coarse_glassless_trim_projects_onto_finest_and_hingeless_donor_stays_chassis():
    """Glass-less side sections (e.g. Viper ACR-X window net) project coarse trim onto
    finest-LOD trim, and legacy hinge-less swinging donor doors never capture split trim (#1379)."""
    plan = _lid_glass_plan({BODY: 38, DOOR: 31})
    plan._hf_panel_boxes = {31: BOX}
    plan.swinging = {DOOR}
    net = _quad(-0.5)
    fine = _section_from_tris("glassLF", [("grille2", net)])
    coarse = _section_from_tris("glassLF", [("grille2", net + [0.002, 0, 0])])
    coarse.subsections[0].lod = 5
    sections = [fine, coarse]
    base = _AssignMap()
    base.set_sub_uniform(id(fine.subsections[0]), DOOR, 2)
    plan._assign[id(sections), 1] = base
    assigned = _AssignMap()
    sid = id(coarse.subsections[0])
    assigned.set_sub_uniform(sid, BODY, 2)
    counts = {coarse.name: Counter({BODY: 2})}
    bind_panes(plan, sections, 5, {}, assigned, counts, finest=1)
    assert [assigned[sid, k] for k in range(2)] == [DOOR, DOOR]
    assert assigned.box_votes[sid][BODY].tolist() == [0, 1]

    # Legacy donor with a hinge-less swinging door (Vandura 200 role 53): split trim must
    # resolve to BODY rather than extending the hinge-less door slot.
    legacy = _lid_glass_plan({BODY: 38, DOOR: 53}, host_free=False)
    legacy.panels[DOOR].records = [_donor_record(hinge=-1)]
    legacy.swinging = {DOOR}
    trim_sec = _section_from_tris("glassRF", [("chrome", _quad(-0.5) * [-1, 1, 1])])
    tsid = id(trim_sec.subsections[0])
    leg_assign = _AssignMap()
    leg_assign[tsid, 0], leg_assign[tsid, 1] = DOOR, BODY
    leg_counts = {trim_sec.name: Counter([DOOR, BODY])}
    bind_panes(legacy, [trim_sec], 1, {}, leg_assign, leg_counts, finest=1)
    assert leg_counts[trim_sec.name] == {BODY: 2}
    assert leg_assign.box_votes[tsid][DOOR].tolist() == [0]
