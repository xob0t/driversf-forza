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
