"""The door and fixed quarter pane can be two islands in one Xbox draw (#1323)."""

from collections import Counter
from types import SimpleNamespace

import numpy as np

from dsfforza.convert.damage.assign_map import _AssignMap
from dsfforza.convert.damage.core import Box
from dsfforza.convert.damage.side_glass import _owner, _panes, bind_panes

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
    pts = np.vstack((_quad(-0.5), _quad(-1.2))).reshape(-1, 3)
    draw = SimpleNamespace(material="window", lod=2, tri_array=lambda: np.arange(12).reshape(-1, 3))
    badge = SimpleNamespace(material="badge", lod=2)
    section = SimpleNamespace(name="lexanLR", subsections=[draw, badge])
    plan = SimpleNamespace(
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


def _resolve(draws):
    plan = SimpleNamespace(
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
                ("lexanLF", "badge", adjacent, [BODY, BODY]),
            ]
        )
        assert result == [[DOOR, DOOR], [DOOR, DOOR, BODY, DOOR], [BODY, BODY]]
