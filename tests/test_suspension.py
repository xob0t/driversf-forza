"""Synthetic transverse links, including both UPVH-to-MODL bindings and wheel settling."""

import struct

import numpy as np
from tests.test_calipers import _with_drsp
from tests.test_hierarchy_gen import _synthetic_layout
from tests.test_lamp_shaders import _container
from tests.test_rear_wheel_part import _host, _leaf

from dsfforza.convert.damage import hierarchy_gen as hg
from dsfforza.convert.forza2dsf import suspension as sus
from dsfforza.convert.forza2dsf.builder import Builder
from dsfforza.convert.forza2dsf.materials import POSITION_SCALE, TRIM, TRIM_LOD1
from dsfforza.formats import upvh


def _walls(*xs):
    return np.array([[(x, -1, -4), (x, 1, 0), (x, -1, 4)] for x in xs], dtype=float)


def test_spans_require_an_open_interval_on_each_side():
    hub = (0.75, 0, 0)
    wheel = _walls(-0.0625, 0.0625)
    assert sus.spans(_walls(-0.5, 0.25, 0.6875), wheel, hub) == [(-0.5, -0.6875, -0.75)]
    assert not sus.spans(_walls(0.7, -0.7), wheel, hub)
    assert not sus.spans(_walls(0.25), wheel + [0, 2, 0], hub)
    assert not sus.spans(_walls(-1, 1), wheel, hub)
    assert sus.spans(_walls(0.5), _walls(0.0625), hub) == [(0.5, 0.8125, 0.8125)]


def test_mirrored_links_move_only_the_outer_end_and_housing():
    mesh = sus._mesh([(0.5, 0.625, 0.75), (-0.5, -0.625, -0.75)], (0.75, 0, 0))
    points, faces, moving, normals = mesh
    assert np.allclose(points[:16] * (-1, 1, 1), points[16:])
    assert np.array_equal(moving.reshape(2, -1).sum(axis=1), [12, 12])
    assert np.allclose(np.ptp(points[:4, 1:], axis=0) * POSITION_SCALE, [233, 339])
    assert np.allclose(np.ptp(points[8:12, 1:], axis=0) * POSITION_SCALE, [391, 405])
    a, b, c = points[faces].transpose(1, 0, 2)
    cross = np.cross(b - a, c - a)
    radial = (cross * normals[faces].mean(axis=1)).sum(axis=1)
    # The shoulder is perpendicular to the shaft and faces inboard.
    shoulder = cross[:, 0] != 0
    assert np.all(cross[shoulder, 0] * a[shoulder, 0] < 0)
    assert np.all(radial[~shoulder] > 0)
    assert np.isfinite(normals).all()


def _draw(builder, triangles):
    pos = triangles.reshape(-1, 3)
    buf = bytearray(28 * len(pos))
    np.ndarray(pos.shape, "<i2", buf, 0, (28, 2))[:] = pos * POSITION_SCALE
    return builder.add_flat(TRIM, buf, list(range(len(pos))))


def test_link_draws_shared_with_correct_parts_in_both_models():
    layout = _synthetic_layout(split_rear_wheel=True)
    gen = hg.generate_hierarchy(layout, spool_id=304, uid_prefix=b"test")
    h = upvh.parse(gen.upvh)
    records = {r.role: r for r in h.records if r.type in (1, 2)}
    centres = (layout.wheel_hubs[27], layout.wheel_hubs[29])
    for kind, mask, material in [(0, 4, TRIM), (2, 2, TRIM_LOD1)]:
        template = hg.build_modl_skeleton(gen, kind=kind)
        ids = upvh.modl_part_uids(template)

        def part(role, ids=ids, kind=kind):
            rec = records[role]
            return ids.index(h.lod_links()[rec.lod_link][1] if kind else rec.uid)

        builder = Builder(b"test")
        lods = {0: {mask: [_draw(builder, _walls(-0.5, 0.5))]}}
        for role, depth in [(27, 0.125), (29, 0.0625)]:
            lods[part(role)] = {mask: [_draw(builder, _walls(-depth, depth))]}
        report = sus.add_parts(builder, lods, mask, gen.upvh, template, centres, exterior=bool(kind))
        assert set(report) == {"188", "190"}
        for role, depth in [(188, 0.125), (190, 0.0625)]:
            rec = records[role]
            (draw,) = lods[part(role)][mask]
            assert draw in lods[0][mask] and draw.material == material
            item = report[str(role)]
            assert item["pair"] == (rec.slot, rec.model)
            assert np.isclose(item["spans"][0][2] - item["spans"][0][1], depth)
            assert len(item["spans"]) == 2
            start = draw.base_vertex * 28
            data = builder.buffers[28]
            assert data[start + 12 : start + 16] == bytes((rec.slot, rec.model, 0, 1))
        assert not sus.add_parts(builder, lods, mask, gen.upvh, template, centres, exterior=bool(kind))


def test_settle_preserves_fixed_mount_and_travel():
    full, exterior = _host()
    mesh = sus._mesh([(0.5, 0.625, 0.75)], (0.75, 0.125, 0))
    raw = sus._encode(mesh, (2, 3), _walls(0.5))
    data = raw + bytes(28)
    reports = {}
    vertices = []
    for kind, vehc in [("full", full), ("exterior", exterior)]:
        reports[kind] = {"188": {"pair": (2, 3), "wheel": 1, "y": 0.125}}
        vertex = _leaf("VXDT", bytes(data))
        vertices.append(vertex)
        _with_drsp(
            vehc,
            _container(
                "VXCK",
                [
                    _leaf("VXHD", struct.pack("<QII", 0, len(data) // 28, 28)),
                    _leaf("VDCL", struct.pack("<13I", 3, 0, 4, 1, 0, 8, 2, 8, 0, 9, 4, 2, 0)),
                    vertex,
                ],
            ),
        )
    sus.settle(None, full, exterior, reports)
    for vertex in vertices:
        out = vertex.payload
        assert out[: 4 * 28] == data[: 4 * 28] and out[-28:] == data[-28:]
        ys = np.ndarray(16, "<i2", out, 2, (28,)) / POSITION_SCALE
        targets = np.ndarray(16, "<f2", out, 22, (28,))
        assert np.allclose(ys, mesh[0][:, 1] - 0.125 * mesh[2], atol=1 / POSITION_SCALE)
        assert np.allclose(targets - ys, 0.1 * mesh[2], atol=1 / POSITION_SCALE)
