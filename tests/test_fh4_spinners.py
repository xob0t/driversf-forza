"""Stock CH2 wheel geometry and per-attempt hub routing without game files."""

from dataclasses import replace
from types import SimpleNamespace as Obj
from unittest.mock import patch

import numpy as np

from dsfforza.convert import fh4, fh4_emblems
from dsfforza.convert import fh4_spinners as sp
from dsfforza.convert.dsf_common import Placement
from dsfforza.convert.forza2dsf import conversion, wheels
from dsfforza.formats import carbin

FINISH = fh4_emblems.Badge((190, 180, 170), b"scratch", (1, 1, 1), (2, 2))
POINTS = np.array([(0, -0.03, 0.04), (0, 0.04, 0.02), (0, 0, -0.08), (0.01, 0, -0.08)])
INDEX = np.array([0, 1, 2, 0, 2, 3])


def _draw(points, indices=INDEX):
    vertices = [carbin.Vertex(tuple(p), (0.3, 0.4), (i / 4, 0.5), (1, 0, 0)) for i, p in enumerate(points)]
    return sp._Draw(FINISH, np.unique(points, axis=0), np.zeros(3), np.full(3, 0.1 / (2 * 32767)), vertices, indices)


def test_reflection_checks_mesh_translation_separately_at_the_snorm_boundary():
    left, right = _draw(POINTS), _draw(POINTS * (1, 1, -1))
    cell = left.half_cell + right.half_cell
    # Both Z origins have the same sign. Compare shape in the mesh frame,
    # even if a one-code difference plus both origins exceeds a code in world space.
    origin = np.array([0, 0, cell[2] / 4])
    left = replace(left, origin=origin, points=left.points + origin)
    right = replace(right, origin=origin, points=right.points + origin)
    right.points[0, 2] += cell[2]
    assert sp._handed(left, right, finest=True)
    assert not sp._handed(left, replace(right, origin=origin * 4), finest=True)
    beyond = np.nextafter(np.float32(cell[2]), np.float32(np.inf))
    right.points[0, 2] += float(beyond) - cell[2]
    assert not sp._handed(left, right, finest=True)


def test_chirality_requires_depth_and_reversed_angular_order():
    left = _draw(POINTS)
    right = _draw(POINTS * (1, 1, -1), INDEX[::-1])
    assert sp._handed(left, right, finest=True)
    assert not sp._handed(left, replace(right, finish=replace(FINISH, mask=b"other")), finest=True)
    assert not sp._handed(left, replace(left, indices=INDEX[::-1]), finest=True)
    assert not sp._handed(left, _draw(POINTS * (1, -1, -1)), finest=False)
    assert not sp._handed(_draw(POINTS * (0, 1, 1)), _draw(POINTS * (0, 1, -1)), finest=True)
    # A different simplification can retain handed radial features at a coarser level.
    edited = right.points.copy()
    edited[-1, 0] += 0.002
    assert not sp._handed(left, replace(right, points=edited), finest=True)
    assert sp._handed(left, replace(right, points=edited), finest=False)


def test_centre_is_neither_an_angular_witness_nor_an_enclosing_direction():
    # The negative-Y pair has equal radii, so the centre sorts first among
    # the unique matches. The two positive-Y radii still prove handedness.
    points = np.array([(0, -4, -3), (0, -4, 3), (0, 0, 0), (1, 0, 0), (0, 2, 1), (0, 1, -3)])
    step = np.full(3, 1 / 32767)
    assert sp._solid(points)
    assert sp._opposite(points, points * (1, 1, -1), step)
    assert not sp._opposite(points, points * (1, -1, -1), step)
    assert not sp._solid(points[:0])
    assert not sp._solid(points[2:4])
    # All three nonzero directions lie in the negative-Y half-plane.
    assert not sp._solid(np.vstack((points[:4], (0, -1, 0))))


def _scene():
    mounts = []
    for corner in ("RR", "LF", "LR", "RF"):
        sign = 1 if corner[0] == "L" else -1
        transform = np.diag([float(sign), 1, sign, 1])
        transform[3, :3] = (-sign, 0, 1 if corner[1] == "F" else -1)
        mounts.append(Obj(transform=transform, bone_name="hub" + corner, draw_groups=1, levels_of_detail=3))
    return Obj(part_wheels=Obj(models=mounts))


def test_physical_binding_rejects_swapped_or_ambiguous_labels():
    scene = _scene()
    mounts = sp._corners(scene)
    assert set(mounts) == {"LF", "RF", "LR", "RR"}
    mounts["LR"].bone_name, mounts["RR"].bone_name = "hubRR", "hubLR"
    assert not sp._corners(scene)
    mounts["LR"].bone_name = "hubLR"
    assert not sp._corners(scene)


def _section(draw, *, tyre=None):
    sections = {}
    if tyre:
        for level in (1, 4):
            fh4.add(sections, "wheel", level, tyre, draw.vertices, INDEX)
    fh4.add(sections, "wheel", 1, "wheel_badge", draw.vertices, draw.indices, emblem=draw.finish)
    return sections["wheel"]


def test_reader_preserves_authored_indices_and_rejects_ambiguous_or_clocked_draws():
    scene = _scene()
    front = sp._corners(scene)["RF"]
    model = Obj(
        transform=np.eye(4),
        skeleton=Obj(bones=[Obj(transform=np.eye(4))]),
        vertex_layouts=[Obj(elements={"POSITION0": Obj(format=13)})],
        set_weights=lambda *_: None,
    )
    mesh = Obj(vertex_layout_id=0, bone_index=0, scale=[0.1] * 3, translate=[0] * 3)
    row = (mesh, "wheel", Obj(wheel_emblem=FINISH), [1], False)
    right = _draw(POINTS * (1, 1, -1), INDEX[::-1])
    data = (POINTS * (1, 1, -1), right.vertices, right.indices, False)
    with (
        patch.object(sp.fh4_paint, "apply", return_value=model),
        patch.object(fh4, "selected_meshes", return_value=[row]) as select,
        patch.object(fh4, "mesh_data", return_value=data),
    ):
        assert sp._draws(None, front, (205, 50, 16), None)[1].indices is right.indices
        for field in ("bone_index", "vertex_layout_id"):
            for index in (-1, 1):
                with patch.object(mesh, field, index):
                    assert not sp._draws(None, front, (205, 50, 16), None)
        for elements in ({}, {"POSITION0": Obj(format=6)}):
            with patch.object(model.vertex_layouts[0], "elements", elements):
                assert not sp._draws(None, front, (205, 50, 16), None)
        select.return_value = [row, row]
        assert not sp._draws(None, front, (205, 50, 16), None)
        select.return_value = [row]
        # A small XZ rotation fits half a cell for the centred wheel (|Z|
        # <= 80 mm), but misses at the source mount (X >= 102.5 mm).
        angle = (mesh.scale[0] / (2 * 32767)) / 0.09
        c, s = np.cos(angle), np.sin(angle)
        tilted = front.transform.copy()
        tilted[:3, :3] = tilted[:3, :3] @ np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])
        with patch.object(front, "transform", tilted):
            assert not sp._draws(None, front, (205, 50, 16), None)
        front.transform[1:3] *= -1
        assert not sp._draws(None, front, (205, 50, 16), None)


def test_missing_counterpart_does_not_split_that_axle():
    left, right = _draw(POINTS), _draw(POINTS * (1, 1, -1), INDEX[::-1])
    args = Obj(ns={}), _scene(), Obj(tyre=(205, 50, 16), rear_tyre=None), {"wheel": _section(left)}, set()
    for missing in ({}, KeyError("file"), {2: right}, {1: left}):
        with patch.object(sp, "_draws", side_effect=[{1: left}, missing, {1: left}, {1: right}]):
            wheels = sp.read(*args)
            assert list(wheels) == ["RR"]
            assert wheels["RR"].subsections[0].indices == INDEX[::-1].tolist()


def test_attempt_preserves_axle_specific_draws_and_removes_split_on_retry():
    front = _section(_draw(POINTS), tyre="tire_front")
    rear = _section(_draw(POINTS), tyre="tire_rear")
    spinner = _section(_draw(POINTS * (1, 1, -1), INDEX[::-1]))
    car = Obj(wheel=[front], scene=Obj(right_spinners={"RF": spinner, "RR": spinner}))
    sides = conversion._side_wheels(car, [rear], [1, 4])
    for corner, original in (("RF", front), ("RR", rear)):
        (copy,) = sides[corner]
        assert copy.subsections[0] is original.subsections[0]
        sub = copy.subsections[-1]
        assert sub is not original.subsections[-1]
        assert [copy.lod_vertices[i] for i in sub.indices] == [spinner.lod_vertices[i] for i in INDEX[::-1]]
        assert original.subsections[-1].indices == (INDEX + 8).tolist()
    assert not conversion._side_wheels(car, [rear], [4])
    front.subsections.append(front.subsections[-1])
    assert list(conversion._side_wheels(car, [rear], [1])) == ["RR"]


def test_only_a_split_pair_gets_individual_arch_frames():
    arches = wheels.wheel_arches([], Placement(0, 0), (0.7, 0, 1), (0.8, 0, -1))
    for kind in (0, 2):
        axles = {(kind, 1): "front", (kind, 2): "rear", (kind, 3): "front"}
        right = {(kind, 3): "RF"}
        assert conversion._part_arch(arches, axles, right, kind, 1).hubs == (((-0.7, 0, -1), -1),)
        assert conversion._part_arch(arches, axles, right, kind, 3).hubs == (((0.7, 0, -1), 1),)
        assert conversion._part_arch(arches, axles, right, kind, 2) is arches["rear"]
        assert conversion._part_arch(arches, {}, {}, kind, 1) is arches["both"]
