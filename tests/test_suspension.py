"""Synthetic transverse links, including both UPVH-to-MODL bindings and wheel settling."""

import struct

import numpy as np
from tests.test_calipers import _with_drsp
from tests.test_hierarchy_gen import _synthetic_layout
from tests.test_lamp_shaders import _container
from tests.test_rear_wheel_part import _host, _leaf

from dsfforza.convert.damage import hierarchy_gen as hg
from dsfforza.convert.forza2dsf import conversion
from dsfforza.convert.forza2dsf import suspension as sus
from dsfforza.convert.forza2dsf.builder import Builder
from dsfforza.convert.forza2dsf.materials import POSITION_SCALE, TRIM, TRIM_LOD1
from dsfforza.formats import upvh


def _walls(*xs):
    return np.array([[(x, -1, -4), (x, 1, 0), (x, -1, 4)] for x in xs], dtype=float)


def test_spans_require_an_open_interval_on_each_side():
    hub = (0.75, 0, 0)
    wheel = _walls(-0.0625, 0.0625)
    assert sus.spans(_walls(-0.5, 0.25, 0.6875), wheel, hub) == [(-0.5, -0.6875, 0)]
    assert not sus.spans(_walls(0.7, -0.7), wheel, hub)
    assert not sus.spans(_walls(0.25), wheel + [0, 2, 0], hub)
    assert not sus.spans(_walls(-1, 1), wheel, hub)
    assert sus.spans(_walls(0.5), _walls(0.0625), hub) == [(0.5, 0.8125, 0)]


def test_floor_above_hub_and_hollow_axle_use_actual_section_height():
    hub = (0.75, 0, 0)
    wheel = _walls(-0.125, 0.125)
    # A raised floor to the left and the lower lip of an uncapped tube on
    # the right. The closer outboard fender and a floor beyond the axle
    # plane are not possible mounts.
    body = np.array(
        [
            [(0, 0.125, -1), (0.5, 0.125, -1), (0.5, 0.125, 1)],
            [(0, -0.0625, 1), (-0.375, -0.0625, -1), (-0.375, -0.0625, 1)],
            [(0.6875, 0.0625, 0), (0.75, 0.0625, -1), (0.75, 0.0625, 1)],
            [(0, 0, 1), (0.5, 0, 1), (0.5, 0, 2)],
        ]
    )
    links = sus.spans(body, wheel, hub)
    assert links == [(0.5, 0.625, 0.125), (-0.375, -0.625, -0.0625)]
    points, faces, normals = sus._mesh(links, hub)
    assert np.allclose(points.reshape(-1, 4, 3).mean(axis=1)[:, 1], [0.125, 0, -0.0625, 0])
    assert np.allclose(((points[4::8] - points[::8]) * normals[::8]).sum(axis=1), 0)
    a, b, c = points[faces].transpose(1, 0, 2)
    assert np.all((np.cross(b - a, c - a) * normals[faces].mean(axis=1)).sum(axis=1) > 0)


def test_section_clipping_and_existing_overlap():
    hub = (0.75, 0, 0)
    wheel = _walls(-0.125, 0.125)
    # Coplanar triangle spanning the centre line. The floor is sloped, so
    # clipping to the wheel's inner X must interpolate the height as well.
    floor = np.array([[(-1, 0.125, 0), (1, 0.375, 0), (1, 0.5, 0)]])
    assert np.allclose(sus._section_mount(floor, hub, 1, 0.625), [0.625, 0.328125])
    assert not sus.spans(np.concatenate((floor, _walls(-0.7, 0.7))), wheel, hub)
    assert not sus.spans(floor + [0, 0, 1], wheel, hub)


def test_open_link_reaches_the_flank_of_a_tapered_hub():
    # Cone tip 100 mm inboard. Each side recedes by one millimetre
    # per millimetre away from the axis. The first contact is between
    # corners where |Y| = |Z| on each sloping side of the trapezoid.
    tip = (-0.1, 0, 0)
    corners = [(0, y, z) for y, z in ((-0.1, -0.1), (-0.1, 0.1), (0.1, 0.1), (0.1, -0.1))]
    wheel = np.array([[tip, a, b] for a, b in zip(corners, corners[1:] + corners[:1])])
    links = sus.spans(_walls(0.5), wheel, (0.75, 0, 0))
    # In half position units: 233 - 466t = 209 + 130t.
    fraction = (233 - 209) / (466 + 130)
    assert np.isclose(links[0][1], 0.65 + (209 + 130 * fraction) / (2 * POSITION_SCALE))
    # Preserve existing overlaps even if the tip is inside the profile.
    assert not sus.spans(_walls(0.66), wheel, (0.75, 0, 0))


def test_open_link_stops_at_domed_disc_before_the_centre_peak():
    tip = (0.1, 0, 0)
    corners = [(0, y, z) for y, z in ((-0.1, -0.1), (-0.1, 0.1), (0.1, 0.1), (0.1, -0.1))]
    wheel = np.array([[tip, a, b] for a, b in zip(corners, corners[1:] + corners[:1])])
    # The square pyramid recedes by max(|Y|, |Z|). The widest corners
    # of the trapezoid touch first, at |Z| = half the upper edge.
    end = 0.6 + 0.1 - 339 / (2 * POSITION_SCALE)
    links = sus.spans(_walls(0.5, -0.5), wheel, (0.6, 0, 0))
    assert np.allclose(links, [(0.5, end, 0), (-0.5, -end, 0)])
    # A recessed wheel centre can also put first contact inboard of the hub.
    wheel[:, :, 0] -= 0.1
    assert not sus.spans(_walls(0.59), wheel, (0.6, 0, 0))


def test_mirrored_links_use_the_same_stock_section_and_outward_winding():
    points, faces, normals = sus._mesh([(0.5, 0.625, 0), (-0.5, -0.625, 0)], (0.75, 0, 0))
    assert np.allclose(points[:8] * (-1, 1, 1), points[8:])
    assert np.allclose(np.ptp(points[:4, 1:], axis=0) * POSITION_SCALE, [233, 339])
    a, b, c = points[faces].transpose(1, 0, 2)
    cross = np.cross(b - a, c - a)
    assert np.all((cross * normals[faces].mean(axis=1)).sum(axis=1) > 0)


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
        for axle, (role, depth) in enumerate([(188, 0.125), (190, 0.0625)]):
            rec = records[role]
            (draw,) = lods[part(role)][mask]
            assert draw in lods[0][mask] and draw.material == material
            item = report[str(role)]
            assert item["pair"] == (rec.slot, rec.model)
            assert np.isclose(item["spans"][0][1], centres[axle][0] - depth)
            assert len(item["spans"]) == 2
            start = draw.base_vertex * 28
            data = builder.buffers[28]
            assert data[start + 12 : start + 16] == bytes((rec.slot, rec.model, 0, 1))
        assert not sus.add_parts(builder, lods, mask, gen.upvh, template, centres, exterior=bool(kind))


def test_recovered_cabin_keeps_its_own_suspension_draws():
    full = {"188": {"wheel": 0}}
    original = {"190": {"wheel": 2}}
    report = {"exterior": {"submodels": 5}, "suspension": {"full": full, "exterior": original}}
    saved = conversion._cabin_reports(report)
    report["exterior"] = {"submodels": 4}
    report["suspension"]["exterior"] = {}
    report.update(saved)
    assert report["exterior"] == {"submodels": 5}
    assert report["suspension"] == {"full": full, "exterior": original}
    assert conversion._cabin_reports({"exterior": {}}) == {"exterior": {}}


def test_settle_preserves_fixed_mount_and_travel():
    full, exterior = _host()
    mesh = sus._mesh([(0.5, 0.625, 0.125)], (0.75, 0.125, 0))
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
    moving = np.arange(8) >= 4
    for vertex in vertices:
        out = vertex.payload
        assert out[: 4 * 28] == data[: 4 * 28] and out[-28:] == data[-28:]
        ys = np.ndarray(8, "<i2", out, 2, (28,)) / POSITION_SCALE
        targets = np.ndarray(8, "<f2", out, 22, (28,))
        assert np.allclose(ys, mesh[0][:, 1] - 0.125 * moving, atol=1 / POSITION_SCALE)
        assert np.allclose(targets - ys, 0.1 * moving, atol=1 / POSITION_SCALE)
