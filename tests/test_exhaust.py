"""Checks for exhaust (exhaust markers on the Forza tailpipes); no game files needed.

uv run python tests/test_exhaust.py     # or every test: uv run python -m tests
"""

from __future__ import annotations

import math
import struct
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from dsfforza.convert import exhaust, exhaust_mounts
from dsfforza.convert.fh4 import parts
from dsfforza.convert.fh4.materials import section_name
from dsfforza.convert.forza2dsf import Placement
from dsfforza.formats import carbin, upvh

MIRROR = struct.pack("<4f", 1.0, 2.0, 3.0, 4.0)  # a table after the markers, to check it moves along


def _record(type_: int, role: int, subtree: int, marker: int = -1) -> bytes:
    rec = bytearray(upvh.RECORD_SIZE)
    rec[:8] = upvh.NONE_UID
    struct.pack_into("<HH", rec, 0x08, type_, role)
    struct.pack_into("<H", rec, 0x14, subtree)
    struct.pack_into("<hhh", rec, 0x1A, marker, -1, -1)
    return bytes(rec)


def _host(exhausts: list[tuple[int, tuple]]) -> bytes:
    """A UPVH like a vanilla car's rear: root, then per (part role, marker
    positions) an exhaust part with its role-0x4D markers, then a steering
    marker (role 47), one mirror entry and an empty PDL."""
    records, table = [], []
    for role, positions in exhausts:
        records.append(_record(1, role, 1 + len(positions)))
        for pos in positions:
            records.append(_record(3, exhaust.ROLE, 1, len(table)))
            table.append(struct.pack("<3f4x4f", *pos, 0.0, 0.0, 0.0, 1.0))
    records.append(_record(3, 47, 1, len(table)))
    table.append(struct.pack("<3f4x4f", 0.4, 0.2, 0.4, 0.0, 0.0, 0.0, 1.0))
    records.insert(0, _record(4, 0, len(records) + 1))
    head = bytearray(upvh.HEADER_SIZE)
    head[:4] = b"AWHF"
    struct.pack_into("<6I", head, 4, 0, 0, 26, len(records), 1, 0)
    struct.pack_into("<H", head, 0x28, len(table))
    head[0x2D] = 1  # mirrors
    return bytes(head) + b"".join(records) + b"".join(table) + MIRROR


TWIN_HOST = [(136, [(-0.49, -0.04, -1.96)]), (15, [(0.49, -0.04, -1.96)])]


def _steering(data: bytes) -> tuple:
    h = upvh.parse(data)
    rec = next(r for r in h.records if r.type == 3 and r.role == 47)
    return struct.unpack_from("<3f", h.table("markers")[rec.marker])


def test_insert_and_remove_marker_records():
    data = _host(TWIN_HOST)
    out = exhaust.insert_marker(data, 2)  # a second marker under the -x exhaust part (record 1)
    h = upvh.parse(out)
    assert len(h.records) == 7 and h.counts["markers"] == 4
    assert h.records[0].subtree == 7 and h.records[1].subtree == 3 and h.records[4].subtree == 2
    assert exhaust.parents(h)[3] == 1 and h.records[3].marker == 3
    assert [m.position for m in exhaust.host_markers(out)][1] == exhaust.host_markers(data)[0].position
    assert _steering(out) == _steering(data) and out.endswith(MIRROR)
    assert exhaust.remove_marker(out, 3) == data
    # Dropping the first marker renumbers the ones after it.
    dropped = exhaust.remove_marker(data, 2)
    h = upvh.parse(dropped)
    assert h.counts["markers"] == 2 and len(h.records) == 5 and h.records[0].subtree == 5
    assert _steering(dropped) == _steering(data) and dropped.endswith(MIRROR)


def test_set_count_keeps_sides():
    quad = _host([(136, [(-0.6, -0.4, -2.2), (-0.5, -0.4, -2.2)]), (15, [(0.5, -0.4, -2.2), (0.6, -0.4, -2.2)])])
    two = exhaust.set_count(quad, 2)
    assert sorted(round(m.position[0], 4) for m in exhaust.host_markers(two)) == [-0.6, 0.6]  # the outer pair
    one = exhaust.set_count(_host([(136, [(-0.49, 0.0, -2.0)])]), 3)
    assert len(exhaust.host_markers(one)) == 3
    assert exhaust.set_count(_host([]), 2) == _host([])  # a host without exhausts gets none


def test_quaternion_turns_minus_z_onto_the_flow():
    assert exhaust.quaternion(exhaust.BACK) == (0.0, 0.0, 0.0, 1.0)
    # Vanilla Classic 06's right-hand side exit: (0, -0.71, 0, 0.71).
    q = exhaust.quaternion((1.0, 0.0, 0.0))
    assert max(abs(a - b) for a, b in zip(q, (0.0, -math.sqrt(0.5), 0.0, math.sqrt(0.5)))) < 1e-9


# --- Forza geometry (Forza space: front at -z; Placement(0, 0) turns it to DSF) -----------


def _section(name: str, tris: list[tuple], material: str = "chrome") -> carbin.Section:
    verts, idx = [], []
    for tri in tris:
        for p in tri:
            idx.append(len(verts))
            verts.append(carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)))
    sub = carbin.SubSection(material, 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), idx)
    return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub])


def _tube(centre, radius, z0, z1, axis=2, n=12) -> list[tuple]:
    """An open tube along Forza z (axis 2) or x (axis 0) from z0 to z1."""
    tris = []
    for k in range(n):
        ring = []
        for a in (2 * math.pi * k / n, 2 * math.pi * (k + 1) / n):
            u, v = radius * math.cos(a), radius * math.sin(a)
            for t in (z0, z1):
                if axis == 2:
                    ring.append((centre[0] + u, centre[1] + v, t))
                else:
                    ring.append((t, centre[1] + v, centre[2] + u))
        a0, a1, b0, b1 = ring
        tris += [(a0, a1, b0), (b0, a1, b1)]
    return tris


def _body(half_width=0.9, length=2.1, height=1.3, step=0.1) -> carbin.Section:
    """A box of small triangles: the body the gaps are measured to (Forza rear at +z)."""
    tris = []
    count = int(2 * length / step)
    for i in range(count + 1):
        z = -length + i * step
        for j in range(int(height / step) + 1):
            y = j * step
            for x in (-half_width, half_width):
                tris.append(((x, y, z), (x, y + 0.01, z), (x, y, z + 0.01)))
    for i in range(int(2 * half_width / step) + 1):
        x = -half_width + i * step
        for j in range(int(height / step) + 1):
            y = j * step
            for z in (-length, length):
                tris.append(((x, y, z), (x + 0.01, y, z), (x, y + 0.01, z)))
    return _section("body", tris)


def test_dual_tips_at_the_rear():
    body = [
        _body(),
        _section("exhaustLa", _tube((0.45, 0.2), 0.04, 1.6, 2.15)),
        _section("exhaustRa", _tube((-0.45, 0.2), 0.04, 1.6, 2.15) + _tube((-0.45, 0.2), 0.03, 1.8, 2.12)),
    ]
    tips = exhaust.find_tips(body, Placement(0.0, 0.0))
    assert len(tips) == 2, tips
    for tip, x in zip(tips, (-0.45, 0.45)):  # DSF x is Forza -x
        assert abs(tip.centre[0] - x) < 1e-3 and abs(tip.centre[1] - 0.2) < 1e-3
        assert abs(tip.centre[2] + 2.15) < 1e-6 and tip.direction == exhaust.BACK


def test_fh4_exhaust_identity_requires_a_whole_pipe_draw():
    model = SimpleNamespace(attachment=(0, r"scene\exterior\chassis\exhaust_a.modelbin"))
    spec = SimpleNamespace(media="ABC_Car_01")
    for name in (
        "exhaustC",
        "exhaust",
        "exhaustCustom",
        "exhaustA",
        "exhaustCLivery",
        "exhaustLCustom",
        "exhaustRCustom",
        "exaustL",
        "exaustC",
        "exhausR",
    ):
        assert parts._exhaust_mesh(name + "_a_LODS0", model, spec)
    assert parts._exhaust_mesh("exhaustC_a_LODS0|exhaustL_a_LODS0|exhaustR_a_LODS0", model, spec)
    for name in (
        "bumperFrameR",
        "damage_exhaustL_label",
        "exhaustC_label",
        "exhaustCover",
        "exhaustTrim",
        "exhaustShroudC",
        "exhaustLF",
        "exhaustRF",
        "exhaustHole",
        "body_exhaustL",
        "exhaustC_a_LODS0|bumperR",
    ):
        assert not parts._exhaust_mesh(name + "_a_LODS0", model, spec)
    model.attachment = (0, "body_a.modelbin")
    assert not parts._exhaust_mesh("exaustC_a_LODS0", model, spec)
    assert section_name("Chassis", "exhaustc") == "body"
    assert section_name("BumperR", "exhaustc") == "bumperRa"


def test_fh4_pipe_draw_respects_attachment_kind():
    spec = SimpleNamespace(media="ABC_Car_01")
    model = SimpleNamespace(meshes=[])
    mat = SimpleNamespace(name="chrome")

    def binding(kind, name):
        mesh = SimpleNamespace(name=name)
        section = section_name(kind, name.partition("_")[0].lower())
        return parts._exhaust_binding(kind, section, model, mesh, mat, spec)

    assert binding("Suspension", "ExhaustR_a_LODS0") == ("body", False)
    assert binding("Suspension", "exhaust_a_LODS0") == ("body", False)
    assert binding("Chassis", "ExhaustR_a_LODS0") == ("exhaust", False)
    assert binding("Exhaust", "exhaust_a_LODS0") == ("body", True)
    assert binding("Chassis", "exhaustTrim_a_LODS0") == ("body", False)


def test_fh4_only_a_matching_wall_and_bore_exclude_the_surround():
    spec = SimpleNamespace(media="KTM_Xbow_13")
    materials = [SimpleNamespace(name=n) for n in ("exhaustHole", "tailpipe", "titanium")]
    meshes = [
        SimpleNamespace(name="exhaustC_a_LODS0", material_id=i, levels_of_detail=3, render_pass=17) for i in range(3)
    ]
    model = SimpleNamespace(meshes=meshes, materials=materials)

    def selected():
        return [parts._pipe_draw(model, m, mat, spec) for m, mat in zip(meshes, materials, strict=True)]

    assert selected() == [True, True, False]
    meshes[0].levels_of_detail = 8
    assert all(selected())
    meshes[0].levels_of_detail = 3
    meshes[1].name = "exhaustL_a_LODS0"
    assert all(selected())
    meshes[1].name = meshes[0].name
    meshes[1].render_pass = 9
    assert all(selected())


def _fh4_pipe(owner, mesh, x, lod=1):
    model = SimpleNamespace(attachment=(0, "exhaustL_a.modelbin"))
    spec = SimpleNamespace(media="ALF_GTA_65")
    pipe = _section(owner.name, _tube((x, 0.2), 0.04, 1.6, 2.15))
    parts.add(
        {owner.name: owner},
        owner.name,
        lod,
        "chrome",
        pipe.lod_vertices,
        np.array(pipe.subsections[0].indices),
        exhaust=parts._exhaust_mesh(mesh, model, spec),
    )
    # split_exposed replaces subsections before the marker pass.
    owner.subsections[-1] = replace(owner.subsections[-1])
    return owner.subsections[-1]


def test_fh4_prefixed_pipe_wins_over_bumper_trim_and_keeps_its_owner():
    place = Placement(-0.4, -0.02)
    owner = _body()
    bumper = _section("bumperRa", _tube((-0.62, 0.3), 0.04, 1.6, 2.15) + _tube((0.62, 0.3), 0.04, 1.6, 2.15))
    body = [owner, bumper]
    assert len(exhaust.find_tips(body, place)) == 2
    profile = exhaust._triangles(body, place)
    pipe = _fh4_pipe(owner, "ALF_exhaustL_001_LODS0", -0.246)
    assert np.array_equal(exhaust._triangles(body, place), profile)
    (tip,) = exhaust.find_tips(body, place)
    assert np.allclose(tip.centre, (0.246, -0.2, -2.17))
    ((entry, band),) = exhaust_mounts._bands(body, place)
    assert entry == exhaust_mounts._entry(tip)
    assert {(sid, sub) for sid, sub, _ in band} == {(id(owner), id(pipe))}


def test_fh4_joined_and_split_pipes_share_one_exterior_lod():
    for centre_lod, side_lod in ((1, 2), (2, 1), (1, 1)):
        bumper = _section("bumperRa", _tube((0.6, 0.3), 0.04, 1.6, 2.15))
        _fh4_pipe(bumper, "exhaustC_a_LODS0", 0, centre_lod)
        side = _section("exhaust", _tube((-0.4, 0.2), 0.04, 1.6, 2.15))
        side.subsections[0].lod = side_lod
        tips = exhaust.find_tips([_body(), bumper, side], Placement(0, 0))
        assert np.allclose(
            [t.centre[0] for t in tips], [x for x, lod in [(0, centre_lod), (0.4, side_lod)] if lod == 1]
        )


def test_side_exit_points_out():
    # A GT1-style pipe ending at the body's side behind the front wheel (Forza -z is the front).
    body = [_body(), _section("exhausta", _tube((0.0, 0.25, -0.7), 0.05, 0.6, 0.92, axis=0))]
    (tip,) = exhaust.find_tips(body, Placement(0.0, 0.0))
    assert tip.direction == (-1.0, 0.0, 0.0) and abs(tip.centre[0] + 0.92) < 1e-6
    assert abs(tip.centre[2] - 0.7) < 1e-3  # DSF z = -Forza z


def test_rear_stagger_and_small_fittings():
    # Two staggered outlets, a bend farther forward and a small fitting at the rim.
    pipes = (
        _tube((-0.3, 0.2), 0.04, 1.6, 2.1)
        + _tube((0.3, 0.2), 0.04, 1.6, 2.04)
        + _tube((-0.3, 0.1), 0.04, 1.6, 2.0)
        + _tube((0.4, 0.2), 0.011, 1.95, 2.1)
    )
    tips = exhaust.find_tips([_body(), _section("exhausta", pipes)], Placement(0, 0))
    assert [t.centre[2] for t in tips] == [-2.04, -2.1]


def test_rear_pair_with_one_pipe_flush_at_the_side():
    # The outer pipe is closer to the side than the back. Its side wall
    # passes the size test, but the two mouths both face backwards.
    pipes = _tube((0.72, 0.2), 0.035, 1.75, 2.06) + _tube((0.85, 0.2), 0.035, 1.75, 2.03)
    tips = exhaust.find_tips([_body(), _section("exhausta", pipes)], Placement(0, 0))
    assert [t.direction for t in tips] == [exhaust.BACK, exhaust.BACK]
    assert [t.centre[2] for t in tips] == [-2.03, -2.06]


def test_disjoint_bores_on_one_band_get_separate_markers_and_sources():
    # An outer bridge joins two pipes into a single end band.
    twin = _tube((0.07, 0.15), 0.035, 1.9, 2.1) + _tube((-0.07, 0.15), 0.035, 1.9, 2.1)
    bridge = [((-0.035, 0.15, 2.1), (0.035, 0.15, 2.1), (0.0, 0.15, 2.09))]  # joins the two rims
    bridge += [((0.035, 0.15, 2.1), (0.035, 0.15, 2.099), (0.0, 0.15, 2.09))]
    bridge += [((-0.035, 0.15, 2.1), (-0.035, 0.15, 2.099), (0.0, 0.15, 2.09))]
    body = [_body(), _section("exhausta", twin + bridge)]
    place = Placement(0, 0)
    tips = exhaust.find_tips(body, place)
    np.testing.assert_allclose([t.centre[0] for t in tips], [-0.07, 0.07])
    bands = list(exhaust_mounts._bands(body, place))
    assert [entry for entry, _ in bands] == [exhaust_mounts._entry(t) for t in tips]
    for i, (_, sources) in enumerate(bands):
        tube = {k for _, _, k in sources if k < len(twin)}
        assert tube and {k // (len(twin) // 2) for k in tube} == {i}
    out, report = exhaust.patch_upvh(_host(TWIN_HOST), tips)
    ms = sorted(exhaust.host_markers(out), key=lambda m: m.position[0])
    assert [round(m.position[0], 4) for m in ms] == [-0.07, 0.07] and "count" not in report
    assert all(m.quaternion == (0.0, 0.0, 0.0, 1.0) for m in ms)


def test_marker_count_follows_the_tips():
    def tip(x):
        return exhaust.Tip((x, -0.3, -2.2), exhaust.BACK, (0.08, 0.08))

    quad = _host([(136, [(-0.6, -0.4, -2.2), (-0.5, -0.4, -2.2)]), (15, [(0.5, -0.4, -2.2), (0.6, -0.4, -2.2)])])
    out, report = exhaust.patch_upvh(quad, [tip(0.0)])
    assert report["count"] == [4, 1] and [m.position for m in exhaust.host_markers(out)] == [
        tuple(struct.unpack("<3f", struct.pack("<3f", 0.0, -0.3, -2.2)))
    ]
    out, report = exhaust.patch_upvh(_host(TWIN_HOST), [tip(x) for x in (-0.6, -0.5, 0.5, 0.6)])
    assert report["count"] == [2, 4]
    assert sorted(round(m.position[0], 3) for m in exhaust.host_markers(out)) == [-0.6, -0.5, 0.5, 0.6]
    assert _steering(out) == _steering(quad) and out.endswith(MIRROR)
    # Six tips on four markers: the nearest neighbours share one.
    out, report = exhaust.patch_upvh(quad, [tip(x) for x in (-0.7, -0.6, -0.2, 0.2, 0.6, 0.7)])
    assert len(exhaust.host_markers(out)) == 4


def test_no_tip_keeps_or_maps_the_host_markers():
    from dsfforza.convert.damage import Box

    data = _host(TWIN_HOST)
    out, report = exhaust.patch_upvh(data, [])
    assert out == data and report["kept"] == "no Forza tip"
    boxes = (Box((-0.9, -0.5, -2.0), (0.9, 1.0, 2.0)), Box((-1.0, -0.5, -2.2), (1.0, 1.0, 2.2)))
    out, report = exhaust.patch_upvh(data, [], boxes)
    xs = sorted(round(m.position[0], 4) for m in exhaust.host_markers(out))
    assert xs == [round(-0.49 / 0.9, 4), round(0.49 / 0.9, 4)]


def test_pipes_in_the_bumper():
    # No exhaust section (the F40): the chrome tubes of the rear bumper are the tailpipes.
    pipes = _tube((0.1, 0.17), 0.03, 1.95, 2.12) + _tube((-0.1, 0.17), 0.03, 1.95, 2.12)
    body = [_body(), _section("bumperRa", pipes)]
    tips = exhaust.find_tips(body, Placement(0.0, 0.0))
    assert [round(t.centre[0], 3) for t in tips] == [-0.1, 0.1], tips
    assert all(t.direction == exhaust.BACK and abs(t.centre[2] + 2.12) < 1e-6 for t in tips)
    # A side exit under the door, flush with the body's side.
    side = _section("body_2", _tube((0.0, 0.15, 0.6), 0.04, 0.7, 0.9, axis=0), "black")
    (tip,) = exhaust.find_tips([_body(), side], Placement(0.0, 0.0))
    assert tip.direction == (-1.0, 0.0, 0.0) and abs(tip.centre[2] + 0.6) < 1e-3


def test_round_parts_that_are_no_pipes():
    def tips(*sections):
        return exhaust.find_tips([_body(), *sections], Placement(0.0, 0.0))

    # A lamp's bezel: the lamp inside it.
    bezel = _section("trunk", _tube((0.6, 0.35), 0.05, 2.08, 2.12))
    lamp = _section("trunk", [((0.6, 0.35, 2.1), (0.62, 0.35, 2.1), (0.6, 0.37, 2.1))], "taillight2S")
    assert tips(bezel, lamp) == []
    assert len(tips(bezel)) == 1
    # Same projection, but the lamp lies behind the tube, outside its axial bounds.
    inset = _section("trunk", [((0.6, 0.35, 2.0), (0.62, 0.35, 2.0), (0.6, 0.37, 2.0))], "taillight2S")
    assert len(tips(bezel, inset)) == 1
    # High on the body (a wing mount), far ahead of the rear, or in the underbody.
    assert tips(_section("trunk", _tube((0.0, 0.9), 0.03, 1.95, 2.12))) == []
    assert tips(_section("bumperRa", _tube((0.3, 0.2), 0.03, 1.2, 1.4))) == []
    assert tips(_section("undercarriagea", _tube((0.1, 0.17), 0.03, 1.95, 2.12), "undercarriage")) == []
    # Exhaust sections come first: a pipe elsewhere doesn't add to theirs.
    found = tips(
        _section("exhausta", _tube((0.45, 0.2), 0.04, 1.6, 2.15)),
        _section("bumperRa", _tube((-0.1, 0.17), 0.03, 1.95, 2.12)),
    )
    assert [round(t.centre[0], 3) for t in found] == [-0.45]


def test_pipe_needs_more_wall_than_cap():
    # One disc on a short tube. The normals still cover every direction,
    # but the cap has more area than the walls.
    tube = _tube((0, 0.2), 0.06, 2.08, 2.10)
    cap = [(a, c, (0, 0.2, 2.08)) for a, _, c in tube[::2]]
    body = _body()
    assert len(exhaust.find_tips([body, _section("bumperRa", tube)], Placement(0, 0))) == 1
    assert exhaust.find_tips([body, _section("bumperRa", tube + cap)], Placement(0, 0)) == []


def test_pipe_must_have_depth_and_two_cross_section_dimensions():
    def tips(tris):
        return exhaust.find_tips([body, _section("bumperRa", tris)], Placement(0, 0))

    body = _body()
    assert tips(_tube((0.0, 0.2), 0.03, 2.095, 2.1)) == []  # shallow trim ring
    assert len(tips(_tube((0.0, 0.2), 0.03, 2.088, 2.1))) == 1
    narrow = _tube((0.0, 0.2), 0.012, 2.04, 2.1)
    assert tips([tuple((x * 1.5, y, z) for x, y, z in tri) for tri in narrow]) == []
    # A piece with a non-finite vertex coordinate must be rejected without hiding a valid pipe.
    valid = _tube((-0.3, 0.2), 0.03, 2.04, 2.1)
    bad = _tube((0.3, 0.2), 0.03, 2.04, 2.1)
    a, b, c = bad[0]
    bad[0] = ((float("nan"), a[1], a[2]), b, c)
    found = tips(valid + bad)
    assert len(found) == 1 and abs(found[0].centre[0] - 0.3) < 1e-3


def test_copied_markers_pop_the_hinge_once():
    from dsfforza.convert import damage

    # A rear bumper part with a hinge (role 36, +0x1C >= 0) whose last child is the exhaust
    # marker: that leaf pops the hinge, (0, 1, 1); a copy after it takes that over.
    data = bytearray(_host([(36, [(-0.49, -0.04, -1.96)])]))
    struct.pack_into("<h", data, upvh.HEADER_SIZE + upvh.RECORD_SIZE + 0x1C, 15)

    def fields(d):
        return [damage._read_tree_fields(r.raw) for r in upvh.parse(d).records]

    def tree(d):
        return damage._tree_fields([r.raw for r in upvh.parse(d).records])

    for k, (bit, leaf, pops) in enumerate(tree(data)):  # as vanilla writes them
        o = upvh.HEADER_SIZE + k * upvh.RECORD_SIZE
        struct.pack_into("<H", data, o + 0x0C, bit)
        struct.pack_into("<HH", data, o + 0x16, leaf, pops)
    data = bytes(data)
    assert fields(data)[2] == (0, 1, 1)
    out = exhaust.insert_marker(data, 2)
    assert fields(out) == tree(out) and fields(out)[2:4] == [(0, 0, 0), (0, 1, 1)]
    assert exhaust.remove_marker(out, 3) == data


def _bent_downturned_pipe(x_forza: float, radius: float = 0.03, pitch_deg: float = 65.0, n: int = 16) -> list[tuple]:
    """A bent rear pipe (Forza space, rear at +z) that runs horizontally at y=0.10, bends down,
    and ends at a planar downturned open rim with a concave inner cone cap (like Omni GLHS #684)."""
    # Rings along the bend: (centre_y, centre_z, tilt_deg from horizontal +z toward -y)
    # Outward-facing outer wall (CCW viewed from outside) + inward-facing inner cone (CCW viewed from mouth).
    rings_spec = [
        (0.10, 1.75, 0.0),
        (0.10, 1.82, 15.0),
        (0.085, 1.87, 35.0),
        (0.05, 1.90, pitch_deg),  # open rim plane
    ]
    rings = []
    for cy, cz, deg in rings_spec:
        rad = math.radians(deg)
        # Rim plane tangent axes: u = (1, 0, 0), v = (0, cos(rad), sin(rad)) so normal = u x v = (0, -sin, cos)
        # Wait: in Forza space rear is +z, downward is -y -> outward normal is (0, -sin(rad), cos(rad)).
        ring = []
        for k in range(n):
            a = 2 * math.pi * k / n
            px = x_forza + radius * math.cos(a)
            py = cy + radius * math.sin(a) * math.cos(rad)
            pz = cz + radius * math.sin(a) * math.sin(rad)
            ring.append((px, py, pz))
        rings.append(ring)

    tris = []
    # Outer tube wall: connect ring r to r+1 with outward radial normals
    for r in range(len(rings) - 1):
        r0, r1 = rings[r], rings[r + 1]
        for k in range(n):
            kn = (k + 1) % n
            # Check outward normal: (r1[k]-r0[k]) ~ +z, (r0[kn]-r0[k]) ~ +theta around +z -> cross is inward, so swap
            tris.append((r0[k], r0[kn], r1[k]))
            tris.append((r1[k], r0[kn], r1[kn]))
    # Inner dark cone from the last ring back up inside the pipe bore, normals facing out of the mouth
    apex = (x_forza, 0.09, 1.85)
    lip = rings[-1]
    for k in range(n):
        kn = (k + 1) % n
        # Viewed from outside the mouth (+normal = (0, -sin, cos)), lip[k] -> lip[kn] is CCW
        tris.append((lip[k], lip[kn], apex))
    return tris


def test_downturned_pipe_uses_open_rim_plane_and_tilt():
    # A downturned rear pipe (Forza x = -0.39 -> DSF x = +0.39, rim centre at DSF (0.39, 0.05, -1.90),
    # rim normal pitched 65 deg down from DSF -z). The bend reaches y = 0.13 and z = -1.927,
    # which the old bounding-box rule placed above the rim with straight-back flow.
    pitch = 65.0
    pipe = _bent_downturned_pipe(-0.39, radius=0.03, pitch_deg=pitch)
    (tip,) = exhaust.find_tips([_body(), _section("exhaustLa", pipe)], Placement(0.0, 0.0))
    assert abs(tip.centre[0] - 0.39) < 1e-3, tip
    assert abs(tip.centre[1] - 0.05) < 1e-3, tip
    assert abs(tip.centre[2] + 1.90) < 1e-3, tip
    expected_dir = (0.0, -math.sin(math.radians(pitch)), -math.cos(math.radians(pitch)))
    assert sum(a * b for a, b in zip(tip.direction, expected_dir)) > 0.999, tip
    # In-plane diameter ~0.06 x 0.06, not misclassified as a twin tip.
    assert tip.size[0] < exhaust.TWIN_ASPECT * tip.size[1], tip
    # Patching UPVH writes a downward-tilted quaternion about x (negative qx, like vanilla Classic 04).
    out, _ = exhaust.patch_upvh(_host([(15, [(0.4, 0.1, -2.0)])]), [tip])
    (m,) = exhaust.host_markers(out)
    qx, qy, qz, qw = m.quaternion
    assert qx < -0.4 and abs(qy) < 1e-5 and abs(qz) < 1e-5 and qw > 0.7, m.quaternion


def test_vertical_90deg_downturned_pipe_keeps_outward_sign_and_single_size():
    # Even at a full 90-degree downturn (normal = (0, -1, 0), perpendicular to BACK),
    # Stokes orientation stays downward and the horizontal rim is not mistaken for a twin tip.
    pipe = _bent_downturned_pipe(-0.80, radius=0.04, pitch_deg=90.0)
    (tip,) = exhaust.find_tips([_body(), _section("exhaustLa", pipe)], Placement(0.0, 0.0))
    assert abs(tip.centre[1] - 0.05) < 1e-3 and abs(tip.centre[2] + 1.90) < 1e-3, tip
    assert tip.direction[1] < -0.999 and abs(tip.direction[2]) < 1e-3, tip
    assert abs(tip.size[0] - 0.08) < 0.01 and abs(tip.size[1] - 0.08) < 0.01, tip


def test_downturned_cavity_does_not_need_a_box_cut():
    # The vertical mouth has no height from behind. Neither the 40 mm
    # connectivity cut nor the 120 mm corner limit should decide its size.
    pipe = _bent_downturned_pipe(-0.45, pitch_deg=90.0)
    body = [_body(), _section("exhausta", pipe)]
    with patch.object(exhaust, "DEPTH", 0.0), patch.object(exhaust, "BOX_DEPTH", 0.0):
        (tip,) = exhaust.find_tips(body, Placement(0, 0))
    np.testing.assert_allclose(tip.centre, (0.45, 0.05, -1.90), atol=1e-9)
    np.testing.assert_allclose(tip.direction, (0, -1, 0), atol=1e-9)
    np.testing.assert_allclose(tip.size, (0.06, 0.06), atol=1e-9)


def test_direct_mouth_requires_a_unique_clear_end_rim():
    pipe = _bent_downturned_pipe(-0.45, pitch_deg=85.0)
    tris = exhaust._triangles([_section("exhausta", pipe)], Placement(0, 0))
    vid = exhaust._welded(tris)
    (piece,) = exhaust._pieces(vid)
    loops = exhaust._rim_loops(tris, vid, piece)
    d = np.asarray(exhaust.BACK)
    rim = exhaust._downturned_mouth(loops, d)
    assert rim is not None
    assert exhaust._lip_reaches_end(rim, d, tris[piece], vid[piece])
    assert exhaust._downturned_mouth([rim, replace(rim, centre=-rim.centre)], d) is None
    for rejected in (
        replace(rim, blocked=True),
        replace(rim, depth=0.0),
        replace(rim, kind="open"),
        replace(rim, normal=d),
        replace(rim, planarity=1.0),
    ):
        assert exhaust._downturned_mouth([rejected], d) is None


def _direct_downturned_lip(step, reach, dz):
    # Forza space. The lip and bend occur in three and two triangles.
    # The two equally far ends occur in three and one respectively.
    base = _bore(end=0.0)
    pts = base.pts[:, [0, 2, 1]] * [1, 1, -1]
    lip = pts[3]
    bevel = lip + [0.0, 0.005, 0.005]
    bend = lip + [0.0, -0.005, step]
    end = lip + [0.01, 0.01, reach]
    side = lip + [0.02, 0.01, 0.0]
    tris = np.array(
        [
            pts[:3],
            pts[[0, 2, 3]],
            [lip, pts[0], bevel],
            [bevel, pts[0], end],
            [bevel, end, side],
            [side, end, pts[0]],
            [lip, pts[2], bend],
            [bend, pts[2], lip + [-0.01, -0.01, reach]],
        ]
    )
    place = Placement(0.0, dz)
    tris = place.points_array(tris)
    vid = exhaust._welded(tris)
    rim = replace(
        base,
        pts=place.points_array(pts),
        centre=place.points_array(base.centre),
        normal=np.array([0.0, -1.0, 0.0]),
        vids=frozenset(vid[:2].ravel()),
    )
    (piece,) = exhaust._pieces(vid)
    openings = exhaust._openings(tris, vid, piece, (exhaust.BACK, 0.0), [rim])
    return any(o.chosen for o in openings)


def test_downturned_lip_follows_bevels_and_level_edges_after_translation():
    assert _direct_downturned_lip(0.005, 0.010, 0.0)  # two-edge bevel
    assert _direct_downturned_lip(0.005, 0.060, 0.0)  # uninterrupted extension beyond the old cut
    for dz in (0.0, -0.3, 0.14, 0.15, 0.23):
        assert _direct_downturned_lip(0.0, 0.010, dz), dz


def test_downturned_lip_cannot_lose_a_tied_extreme_after_translation():
    # The second branch recedes first. Rounding the reachable end one ULP
    # further out would drop the unreachable one from the set of targets.
    for dz in (-0.29, 0.0, -0.3, 0.14, 0.15, 0.23):
        assert not _direct_downturned_lip(-0.005, 0.010, dz), dz


def test_direct_mouth_retains_only_incident_source_triangles():
    pipe = _bent_downturned_pipe(-0.45, pitch_deg=85.0)
    tris = exhaust._triangles([_section("exhausta", pipe)], Placement(0, 0))
    vid = exhaust._welded(tris)
    (piece,) = exhaust._pieces(vid)
    loops = exhaust._rim_loops(tris, vid, piece)
    (rim,) = [lp for lp in loops if exhaust._is_mouth(lp, np.asarray(exhaust.BACK))]
    ((tip, part),) = exhaust._tip_parts(tris, np.empty((0, 3)))
    np.testing.assert_allclose(tip.centre, rim.centre)
    assert set(part) == {i for i, row in enumerate(vid) if rim.vids.intersection(row)}
    assert len(part) < len(tris)


def test_straight_capped_pipe_keeps_straight_back_flow():
    # A straight horizontal rear pipe (0 deg pitch) stays straight back with identity quaternion.
    pipe = _bent_downturned_pipe(0.45, radius=0.04, pitch_deg=0.0)
    (tip,) = exhaust.find_tips([_body(), _section("exhaustRa", pipe)], Placement(0.0, 0.0))
    assert abs(tip.centre[0] + 0.45) < 1e-3 and abs(tip.centre[2] + 1.90) < 1e-3, tip
    assert abs(tip.direction[2] + 1.0) < 1e-6 and abs(tip.direction[1]) < 1e-6, tip
    out, _ = exhaust.patch_upvh(_host([(136, [(-0.4, 0.1, -2.0)])]), [tip])
    (m,) = exhaust.host_markers(out)
    assert max(abs(a - b) for a, b in zip(m.quaternion, (0.0, 0.0, 0.0, 1.0))) < 1e-6, m.quaternion


def test_slash_cut_straight_pipe_places_marker_on_rim_plane():
    # A straight tube whose rim is bevelled at 30 deg downward: marker sits at the rim centroid
    # (not floating at the upper overhang) and follows the bevel normal.
    n = 16
    r = 0.04
    rad = math.radians(30.0)
    front = [(0.3 + r * math.cos(2 * math.pi * k / n), 0.2 + r * math.sin(2 * math.pi * k / n), 1.8) for k in range(n)]
    rim = [
        (
            0.3 + r * math.cos(2 * math.pi * k / n),
            0.2 + r * math.sin(2 * math.pi * k / n),
            2.10 + r * math.sin(2 * math.pi * k / n) * math.tan(rad),
        )
        for k in range(n)
    ]
    tris = []
    for k in range(n):
        kn = (k + 1) % n
        tris += [(front[k], front[kn], rim[k]), (rim[k], front[kn], rim[kn])]
        tris.append((rim[k], rim[kn], (0.3, 0.2, 1.95)))
    (tip,) = exhaust.find_tips([_body(), _section("exhaustRa", tris)], Placement(0.0, 0.0))
    assert abs(tip.centre[0] + 0.3) < 1e-3 and abs(tip.centre[1] - 0.2) < 1e-3, tip
    assert abs(tip.centre[2] + 2.10) < 1e-3, tip  # rim plane centre, not overhang at -2.123
    expected = (0.0, -math.sin(rad), -math.cos(rad))
    assert sum(a * b for a, b in zip(tip.direction, expected)) > 0.999, tip


def test_pipe_angular_gap_and_cone_rejection():
    body = _body()
    # A 4-sided rectangular box along z has 90-degree normal gaps (> PIPE_MAX_GAP = 45 deg): rejected.
    box = _tube((0.0, 0.2), 0.04, 1.95, 2.12, n=4)
    assert exhaust.find_tips([body, _section("bumperRa", box)], Placement(0, 0)) == []
    # An 8-sided (45-deg gap) tube passes.
    oct_tube = _tube((0.0, 0.2), 0.04, 1.95, 2.12, n=8)
    assert len(exhaust.find_tips([body, _section("bumperRa", oct_tube)], Placement(0, 0))) == 1
    # A 55-deg cone (|n . z| ~ 0.57 > PIPE_MEAN_WALL = 0.5, like a countersunk mount) is rejected.
    n = 16
    r0, r1, z0, z1 = 0.005, 0.025, 2.085, 2.115  # slope dr/dz = 0.02/0.03 -> |n_z| = 0.555
    cone = []
    for k in range(n):
        a0, a1 = 2 * math.pi * k / n, 2 * math.pi * (k + 1) / n
        p00 = (r0 * math.cos(a0), 0.2 + r0 * math.sin(a0), z0)
        p01 = (r0 * math.cos(a1), 0.2 + r0 * math.sin(a1), z0)
        p10 = (r1 * math.cos(a0), 0.2 + r1 * math.sin(a0), z1)
        p11 = (r1 * math.cos(a1), 0.2 + r1 * math.sin(a1), z1)
        cone += [(p00, p10, p01), (p01, p10, p11)]
    assert exhaust.find_tips([body, _section("trunk", cone)], Placement(0, 0)) == []
    # A mildly flared side pipe (slope ~20 deg, |n_x| ~ 0.34 < PIPE_MEAN_WALL) passes.
    flared = []
    for k in range(n):
        a0, a1 = 2 * math.pi * k / n, 2 * math.pi * (k + 1) / n
        p00 = (0.85, 0.15 + 0.035 * math.sin(a0), 0.6 + 0.035 * math.cos(a0))
        p01 = (0.85, 0.15 + 0.035 * math.sin(a1), 0.6 + 0.035 * math.cos(a1))
        p10 = (0.90, 0.15 + 0.053 * math.sin(a0), 0.6 + 0.053 * math.cos(a0))
        p11 = (0.90, 0.15 + 0.053 * math.sin(a1), 0.6 + 0.053 * math.cos(a1))
        flared += [(p00, p10, p01), (p01, p10, p11)]
    (tip,) = exhaust.find_tips([body, _section("body", flared)], Placement(0, 0))
    assert tip.direction[0] < -0.9


def test_twin_aspect_uses_circle_packing_ratio():
    # Width/height = 1.9 (< 2.0): single wide oval takes 1 marker even on a 2-marker host.
    oval = exhaust.Tip((0.0, 0.2, -2.1), exhaust.BACK, (0.19, 0.10))
    out, report = exhaust.patch_upvh(_host(TWIN_HOST), [oval])
    assert report["count"] == [2, 1] and len(exhaust.host_markers(out)) == 1
    # Width/height = 2.0: fits two tangent circles side by side, keeps both host markers.
    twin = exhaust.Tip((0.0, 0.2, -2.1), exhaust.BACK, (0.20, 0.10))
    out, report = exhaust.patch_upvh(_host(TWIN_HOST), [twin])
    assert "count" not in report and len(exhaust.host_markers(out)) == 2


def test_body_profile_ignores_upper_wing_overhang():
    # A high rear wing hanging 1.5 m past the rear bumper must not inflate rear_gap
    # and reject the real tailpipe (window-free lower-half body profile).
    wing = _section("winga", [((-0.8, 1.25, 3.6), (0.8, 1.25, 3.6), (0.0, 1.25, 3.4))])
    pipe = _section("exhausta", _tube((0.45, 0.2), 0.04, 1.8, 2.12))
    (tip,) = exhaust.find_tips([_body(), wing, pipe], Placement(0.0, 0.0))
    assert abs(tip.centre[2] + 2.12) < 1e-3 and tip.gap < 0.01


def _bore(x=0.0, y=0.0, end=2.0, radius=0.04):
    centre = np.array([x, y, -end])
    pts = centre + radius * np.array([(1, 0, 0), (0, 1, 0), (-1, 0, 0), (0, -1, 0)])
    return exhaust._RimLoop(
        "cavity",
        frozenset(range(4)),
        pts,
        centre,
        np.array(exhaust.BACK),
        2 * radius**2,
        0.0,
        (2 * radius, 2 * radius),
        0.05,
        False,
        ((0, 3), (3, 2), (2, 1), (1, 0)),
    )


def _band(rim, gap=0.0):
    return exhaust._Opening(
        exhaust.BACK, gap, rim.pts.min(0), rim.pts.max(0), -rim.centre[2], np.array([0, 1]), [rim], [rim]
    )


def test_projected_rims_disjoint_despite_overlapping_box_corners():
    a, b = _band(_bore()), _band(_bore(0.05, 0.05))
    assert (a.hi[:2] > b.lo[:2]).all()
    assert not a.overlaps(b) and not b.overlaps(a)
    assert a.overlaps(_band(_bore(0.03, 0.03)))
    assert not a.overlaps(replace(b, direction=(1.0, 0.0, 0.0)))


def test_barrels_use_mouth_plane_and_transitive_overlap():
    a = _bore()
    small = _bore(radius=0.03)
    b, c = _bore(0.06), _bore(0.12)
    assert len(exhaust._barrels([a, small, c, b])) == 1
    # A pair of vertical barrels has identical x/y projections.
    down = replace(a, normal=np.array([0.0, -1.0, 0.0]), pts=a.pts[:, [0, 2, 1]])
    assert len(exhaust._barrels([down, replace(down, pts=down.pts + [0, 0, 0.1])])) == 2


def test_nearby_cavity_can_replace_only_an_empty_shroud():
    outer = _band(_bore(radius=0.12))
    empty = replace(outer, fitting=[], chosen=[])
    left, right = (_band(_bore(x, end=1.95), 0.05) for x in (-0.05, 0.05))
    kept, replaced = exhaust._outermost([left, right, empty])
    assert kept == [left, right] and replaced[empty] == {left, right}
    for front in (outer, replace(outer, chosen=[])):
        assert exhaust._outermost([left, front])[0] == [front]
    for back in (replace(left, gap=exhaust.REACH + 0.01), _band(replace(_bore(end=1.95), kind="open"))):
        assert exhaust._outermost([back, empty])[0] == [empty]


def test_fittings_need_planar_evidence_and_preserve_mirrors_and_broken_rims():
    left = _band(_bore(-0.5))
    right = replace(_band(_bore(0.5)), fitting=[], chosen=[])
    fitting = replace(_band(_bore(0.2)), fitting=[], chosen=[])
    broken = replace(_band(replace(_bore(-0.3), planarity=0.5)), chosen=[])
    assert exhaust._reject_fittings([broken, fitting]) == [broken, fitting]
    assert exhaust._reject_fittings([left, right, broken, fitting]) == [left, right, broken]


def test_opposing_open_ends_require_unanimous_cavity_normals():
    up = np.array([0.0, 1.0, 0.0])
    cavity = _band(replace(_bore(), normal=up))
    parallel = _band(replace(_bore(), kind="open", normal=up))
    opposite = _band(replace(_bore(), kind="open", normal=-up))
    assert exhaust._reject_fittings([cavity, parallel, opposite]) == [cavity, parallel]
    both = [cavity, _band(replace(_bore(), normal=-up)), opposite]
    assert exhaust._reject_fittings(both) == both


def test_named_only_fallback_accepts_top_exits_and_tracks_source():
    # Rotate a real cavity so its outward normal points straight up. The
    # rear box is also more than MAX_GAP inside the body.
    pipe = _bent_downturned_pipe(0.0, pitch_deg=0.0)[-16:]
    stack = [[(x, z - 1.0, -y) for x, y, z in tri] for tri in pipe]
    body = [_body(), _section("exhausta", stack)]
    place = Placement(0, 0)
    tris = exhaust._triangles(body[1:], place)
    others = exhaust._triangles(body[:1], place)
    assert not exhaust._tip_parts(tris, others, named=False)
    (tip,) = exhaust.find_tips(body, place)
    np.testing.assert_allclose(tip.direction, [0, 1, 0], atol=1e-9)
    ((entry, source),) = exhaust_mounts._bands(body, place)
    assert entry == exhaust_mounts._entry(tip) and source


def test_open_boundary_reach_uses_weld_cell_projected_onto_the_normal():
    # For a diagonal exit the cell spans sqrt(2) * WELD along its normal.
    base = _bore(end=0.0)
    normal = np.array([1.0, 0.0, -1.0]) / math.sqrt(2)
    pts = base.pts.copy()
    pts[:, 0] /= math.sqrt(2)
    pts[:, 2] = pts[:, 0]

    def exits(distance):
        tris = np.array([pts[:3], pts[1:], [pts[0], pts[1], distance * normal]])
        vid = exhaust._welded(tris)
        loop = replace(base, kind="open", pts=pts, normal=normal, vids=frozenset(vid[:2].ravel()))
        (piece,) = exhaust._pieces(vid)
        return exhaust._physical_exits(tris, vid, [(piece, [(exhaust.BACK, 0.0)], [loop])])

    bound = math.sqrt(2) * exhaust.WELD
    assert len(exits(0.99 * bound)) == 1
    assert not exits(1.01 * bound)
    assert not exits(math.nan)


def test_fallback_reach_precedes_cavity_preference_and_concentric_culling():
    rim = _bore()
    outer = _bore(radius=0.05)
    tube = replace(_bore(0.2), kind="open")
    tris = np.array([rim.pts[:3], rim.pts[1:]])
    vid = np.array([[0, 1, 2], [1, 2, 3]])

    def exits(*pairs):
        pieces = [(np.array([0, 1]), [(exhaust.BACK, gap)], [lp]) for gap, lp in pairs]
        return exhaust._physical_exits(tris, vid, pieces)

    assert len(exits((2, rim), (2, outer), (2, tube))) == 1
    (nearest,) = exits((2.5, rim), (2, tube))
    assert nearest.chosen[0] is tube
    for bad in (
        replace(rim, planarity=1),
        replace(rim, blocked=True),
        replace(rim, depth=0.0),
        replace(rim, normal=np.array([0.0, 0.0, 1.0])),
        replace(rim, span=(0.001, 0.04)),
        replace(rim, span=(0.04, 0.6)),
        replace(tube, pts=tube.pts + [0, 0, 0.1]),
    ):
        assert not exits((2, bad))


def test_side_tube_inlets_are_not_the_exterior_ends():
    # As on the Sagaris, each open boundary points in at the muffler.
    pieces = []
    tris = []
    for side in (-1, 1):
        tube = np.asarray(_tube((0, 0.2, -1.5), 0.05, 0.3, 0.8, axis=0))
        tube[:, :, 0] *= side
        offset = len(tris)
        tris.extend(tube)
        ring = tube[:, :, 0] == side * 0.3
        pts = tube[ring]
        rim = replace(_bore(), kind="open", normal=np.array([-side, 0.0, 0.0]), centre=pts.mean(0), pts=pts)
        pieces.append((np.arange(offset, len(tris)), [(exhaust.BACK, 0.2)], [rim]))
    tris = np.asarray(tris)
    vid = exhaust._welded(tris)
    ends = exhaust._physical_exits(tris, vid, pieces)
    assert sorted(o.tip.centre[0] for o in ends) == [-0.8, 0.8]
    for o in ends:
        assert o.tip.centre[0] * o.tip.direction[0] > 0
        assert np.all((abs(tris[o.part, :, 0]) == 0.8).any(axis=1))


def test_oversized_sill_cut_cannot_be_refined_into_a_pipe():
    band = replace(_band(_bore()), hi=np.ones(3), fitting=[], chosen=[])
    assert not band.fits()
    vid = np.array([[0, 1, 2], [1, 2, 3]])
    assert exhaust._refine(band, band.part, vid, [_bore()], _bore().pts[vid]) == [band]


def test_nonplanar_sibling_keeps_box_and_evidence():
    a = _bore()
    broken = replace(_bore(0.1), planarity=0.5)
    assert not exhaust._choose_rims([a, broken], a.normal, 2.0)
    assert exhaust._choose_rims([a, replace(broken, area=0.0)], a.normal, 2.0) == [a]


def test_bezel_requires_two_disjoint_visible_cavities():
    box = replace(_band(replace(_bore(radius=0.15), planarity=0.2)), chosen=[])
    left, right = (_band(_bore(x, end=1.95), 0.05) for x in (-0.05, 0.05))
    # A triangle along the top of the bezel, clear of both centre rays.
    tris = np.array([[[-0.1, 0.1, -2], [0.1, 0.1, -2], [0, 0.15, -2]]])

    def test(*inner):
        owners = {o: (np.array([i]), o.fitting) for i, o in enumerate((box, *inner))}
        return exhaust._bezel(box, owners, tris)

    assert test(left, right)
    assert not test(left, replace(right, gap=0.20))
    assert not test(left, _band(_bore(-0.05, end=1.96, radius=0.03)))
    assert not test(left, replace(right, chosen=[]))
    tris[0] = [[-0.1, -0.1, -2], [0.1, -0.1, -2], [0, 0.2, -2]]
    assert not test(left, right)


def test_annular_wall_recovers_only_opposite_inward_strip_with_cavity_evidence():
    tris = np.array(_tube((0, 0, 0), 0.04, -2, -1.9))
    vid = exhaust._welded(tris)
    (piece,) = exhaust._pieces(vid)
    (rim,) = [r for r in exhaust._rim_loops(tris, vid, piece) if r.kind == "open" and r.normal[2] < 0]
    (band,) = exhaust._openings(tris, vid, piece, (exhaust.BACK, 0), [])

    def refine(*loops):
        (found,) = exhaust._refine(band, piece, vid, [rim, *loops], tris)
        return found.chosen

    assert not refine()
    # Simulate the lower sibling on the same housing, off this cut.
    evidence = replace(_bore(), vids=frozenset({100, 101, 102, 103}))
    (mouth,) = refine(evidence)
    np.testing.assert_allclose(mouth.centre, [0, 0, -2], atol=1e-12)
    assert math.isclose(mouth.depth, 0.1)
    assert not exhaust._strip_boundary(rim, vid[:-1])
    reversed_face = vid.copy()
    reversed_face[0] = vid[0, ::-1]
    assert not exhaust._strip_boundary(rim, reversed_face)
    # Same two rings with the wall facing out instead of in.
    inverted = replace(rim, edges=tuple((b, a) for a, b in rim.edges), normal=-rim.normal)
    assert not list(exhaust._strip_mouths(tris[:, ::-1], vid[:, ::-1], piece, [inverted]))


def test_inlet_box_requires_unique_support_and_undersized_competitors():
    a, b = (replace(_band(_bore(x)), fitting=[], chosen=[]) for x in (-0.2, 0.2))
    inlet = replace(_bore(-0.2, end=1.9), kind="open", normal=-np.array(exhaust.BACK))
    small = replace(inlet, span=(0.04, 0.004))
    tris = np.array([inlet.pts[:3], inlet.pts[1:]])

    def select(first, second):
        owners = {a: (a.part, [first]), b: (b.part, [second])}
        return exhaust._inlet_box([a, b], owners, tris)

    assert select(inlet, small) == [a]
    assert select(inlet, inlet) == [a, b]
    assert select(inlet, replace(inlet, normal=-inlet.normal)) == [a, b]
    assert select(replace(inlet, blocked=True), small) == [a, b]
    assert select(replace(inlet, depth=0), small) == [a, b]
    tris[0, 0, 2] += 2 * exhaust.WELD
    assert select(inlet, small) == [a, b]


def _side_fan(radius, depth=0.02, z=-1.0):
    # Rotate the -z lip onto +x. The apex sits inside the pipe.
    rim = _bore(radius=radius, end=0)
    pts = rim.pts[:, [2, 1, 0]] + [0.7, 0, z]
    apex = [0.7 - depth, 0, z]
    return np.array([(pts[a], pts[b], apex) for a, b in rim.edges])


def _side_result(tris):
    vid = exhaust._welded(tris)
    pieces = [(p, [], exhaust._rim_loops(tris, vid, p)) for p in exhaust._pieces(vid)]
    piece, _, loops = pieces[0]
    box = replace(_band(_bore(), 0.01), direction=(1.0, 0.0, 0.0), fitting=[], chosen=[])
    lo, hi = np.array([[0.0, 0.0, -2.0]]), np.array([[0.9, 1.0, 0.0]])
    return exhaust._named_outlets([box], {box: (piece, loops)}, pieces, tris, vid, lo, hi)


def test_side_cavity_needs_unique_terminal_lip_and_whole_mesh_clearance():
    fan = _side_fan(0.04)
    (opening,) = _side_result(fan)
    assert opening.cavity and math.isclose(opening.gap, 0.2)
    np.testing.assert_allclose(opening.tip.centre, [0.7, 0, -1])
    second = _side_fan(0.04, z=-1.2)
    wall = np.array([[[0.75, -0.1, -1.1], [0.75, 0.1, -1.1], [0.75, 0, -0.9]]])
    for other in (second, wall):
        (box,) = _side_result(np.concatenate([fan, other]))
        assert not box.chosen


def test_small_conical_fan_requires_recess_and_exact_apex_incidence():
    fan = _side_fan(0.012)
    vid = exhaust._welded(fan)
    (rim,) = [lp for lp in exhaust._rim_loops(fan, vid, np.arange(len(fan))) if lp.kind == "cavity"]
    assert not exhaust._physical_mouth(rim)
    assert exhaust._conical_fan(rim, fan, vid)
    assert not exhaust._conical_fan(rim, _side_fan(0.012, depth=-0.02), vid)
    assert not exhaust._conical_fan(rim, fan[:-1], vid[:-1])
    extra = np.concatenate([vid, [[vid[0, 2], 10, 11]]])
    assert not exhaust._conical_fan(rim, np.concatenate([fan, fan[:1]]), extra)
    tube = np.asarray(_tube((0, 0, -1), 0.012, 0.6, 0.7, axis=0))
    assert not _side_result(tube)[0].chosen


def test_small_fan_side_recut_preserves_gap_and_sources_under_translation():
    for dz in (0, -0.30, 0.23):
        fan = _side_fan(0.012, z=-1 + dz)
        (opening,) = _side_result(fan)
        assert opening.cavity and math.isclose(opening.tip.gap, 0.2)
        np.testing.assert_allclose(opening.tip.centre, [0.7, 0, -1 + dz])
        np.testing.assert_allclose(opening.tip.direction, [1, 0, 0])
        assert set(opening.part) == set(range(len(fan)))


def test_small_fans_need_separate_bores_on_a_shared_end():
    a = _side_fan(0.012)

    def pair(z):
        b = _side_fan(0.009, depth=0.025, z=z)
        # A level bridge connects both lips without sharing an apex.
        bridge = [[a[1, 0], b[1, 0], [0.68, -0.04, -1]]]
        return _side_result(np.concatenate([a, b, bridge]))

    left, right = pair(-0.96)
    assert left.cavity and right.cavity
    assert set(left.part) & set(right.part) == {8}
    (box,) = pair(-1)
    assert not box.chosen
