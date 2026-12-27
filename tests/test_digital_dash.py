"""Checks for src/dsfforza/convert/digital_dash.py and formats/anark.py that need no game files.

uv run python tests/test_digital_dash.py     # or every test: uv run python -m tests digital_dash
"""

from __future__ import annotations

import itertools
import math

import numpy as np

from dsfforza.convert import dash_scene as ds
from dsfforza.convert import digital_dash as dd
from dsfforza.formats import anark


def test_name_hash():
    # Anark's class and property hashes (h = (h + c) * 65599 from 0; keys keep 24 bits).
    assert anark.h32("Scene") == 0x068C6274 and anark.h32("Camera") == 0xF36612BB
    assert anark.h24("position.x") == 0x7C230D


def test_digi_data_is_what_the_engine_writes():
    # FUN_00891670: mph digits units first, (digit + 1) x 23/256, 0 for a leading blank.
    d = dd.digi_data(107, 3500, 3, 7000)
    assert abs(d[(2, 0)] - 8 * 23 / 256) < 1e-9 and abs(d[(2, 1)] - 1 * 23 / 256) < 1e-9
    assert abs(d[(2, 2)] - 2 * 23 / 256) < 1e-9 and d[(2, 3)] == 0.0
    assert abs(d[(1, 0)] - 0.25) < 1e-9 and abs(d[(6, 0)] - 3 / 7) < 1e-9
    assert dd.digi_data(5, 0, 0, 7000)[(2, 1)] == 0.0  # 5 mph: the tens cell is blank


def test_rpm_strips_leave_static_channel_untouched():
    data = dd.digi_data(62, 12500, 3, 12000)
    assert [data[s] for s in dd.TACH_DIGITS] == [n * 23 / 512 for n in (1, 1, 1, 3, 2)]
    assert dd.digi_data(0, 0, 0, 7250, rpm_floor=650) == dd.digi_data(0, 650, 0, 7250)
    assert dd.STATIC not in data
    assert 11 * dd.TACH_PITCH <= 0.5
    assert dd.digi_data(0, 123.5, 1, 8000)[dd.TACH_DIGITS[0]] == 5 * 23 / 512


def _patch():
    # A 0.2 x 0.1 m display in z = -0.7, UV0 0..1 across it, showing render-target
    # pixels 100..900 x 200..600 (transform scale 800/1280, 400/720).
    pts = [(0.0, 0.0, -0.7), (0.2, 0.0, -0.7), (0.2, 0.1, -0.7), (0.0, 0.1, -0.7)]
    uv = [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0)]
    tris = [(0, 1, 2), (0, 2, 3)]
    t = (100 / 1280, 800 / 1280, 200 / 720, 400 / 720)
    return dd.DisplayPatch(
        "interior", 0, t, [[pts[i] for i in tr] for tr in tris], [[uv[i] for i in tr] for tr in tris], (0, 0, 1)
    )


def test_display_patch_maps_the_scene_onto_the_display():
    p = _patch()
    assert p.window() == (100.0, 900.0, 200.0, 600.0)
    centre = p.point(500, 400)
    assert all(abs(a - b) < 1e-9 for a, b in zip(centre, (0.1, 0.05, -0.7), strict=True))
    top_left = p.point(100, 200, lift=0.001)  # render-target y down, display v up
    assert all(abs(a - b) < 1e-9 for a, b in zip(top_left, (0.0, 0.1, -0.699), strict=True))
    outside = p.point(1000, 400)  # extrapolated from the nearest triangle
    assert abs(outside[0] - 0.225) < 1e-9


def test_kmh_scene_needles_count_mph():
    # FER_458Spider_12's km/h scene (#593): its speed needle turns 235.9 deg over
    # SPEED_MAX 370 km/h. DSF's gauge 2 counts degrees per 80 mph and p605 clamps in mph
    # (cockpit.geometry.GAUGE_UNITS, SPEED_DIAL_PARAM), so the needle must reach 100 on
    # the face (100 km/h) at 62.1 mph: 0.6376 deg/km/h is 1.0261 deg/mph, sweep 82
    # (51 before the fix), and the dial ends at 370 / 1.609344 = 229.9 mph.
    from dsfforza.convert.cockpit import displays
    from dsfforza.convert.cockpit.geometry import GAUGE_IDS, GAUGE_UNITS

    per_kmh, top_kmh = 235.9 / 370.0, 370.0
    per_mph, top_mph = dd.gauge_scale("speed", per_kmh, top_kmh, "kmh")
    assert abs(per_mph - per_kmh * 1.609344) < 1e-12 and abs(top_mph - 370.0 / 1.609344) < 1e-12
    assert abs(per_mph * top_mph - 235.9) < 1e-9  # the sweep over the face is the scene's
    assert dd.gauge_scale("speed", per_kmh, top_kmh, "mph") == (per_kmh, top_kmh)
    assert dd.gauge_scale("tach", 0.03, 9000.0, "kmh") == (0.03, 9000.0)  # rpm either way
    p = _patch()
    needle = {
        "family": "speed",
        "patch": p,
        "pivot": (500.0, 400.0),
        "pivot3d": p.point(500, 400),
        "corners": [p.point(x, y, dd.NEEDLE_LIFT) for x, y in ((500, 398), (700, 398), (700, 402), (500, 402))],
        "rgba": np.full((8, 400, 4), (255, 40, 0, 255), np.uint8),
        "per_unit": per_mph,
        "rest_deg": 0.0,
        "reverse": False,
        "top": top_mph,
    }
    plan = dd.DigitalPlan(4, 4, bytearray(64), needles=[needle])
    [(gauge, cal)] = displays.dash_needles(plan, 2)
    assert cal.gauge_id == GAUGE_IDS["speed"] and cal.sweep == round(per_kmh * 1.609344 * GAUGE_UNITS["speed"]) == 82
    assert cal.dial_max == 229.9
    assert abs(abs(gauge.sweep_deg) - 235.9) < 1e-9
    # The engine's needle at 100 km/h (62.1 mph) is where the scene's needle is at 100 km/h.
    engine_deg = cal.sweep * (100 / 1.609344) / GAUGE_UNITS["speed"]
    assert abs(engine_deg - per_kmh * 100) < 0.2  # within the gauge table's whole degrees


def test_scene_needle_keeps_crop_edges_hub_and_orientation():
    import struct
    from types import SimpleNamespace
    from unittest.mock import Mock, patch

    from dsfforza.convert.cockpit import displays, interior

    # Asymmetric hub at the left, a narrow red shaft, and a faint edge
    # outside the alpha > 0.3 pixels used to identify a turning needle.
    image = np.zeros((8, 48, 4), np.uint8)
    image[:7, :7] = (0, 255, 0, 255)
    image[3:5, 7:] = (255, 0, 0, 255)
    image[7, 3] = (0, 255, 0, 40)
    p = _patch()
    dash = Mock()
    dash.number.return_value = 90
    # Rest turns the right-pointing image up. 90 mph turns it back clockwise.
    turn = ((500, 400), -math.pi / 180, math.pi / 2, -math.pi / 2)
    with (
        patch.object(dd.needles, "_turning", return_value={7: "speed"}),
        patch.object(dd.needles, "_subtree", return_value={7, 8}),
        patch.object(dd.needles, "_pose"),
        patch.object(dd.needles, "_fit_needle_turn", return_value=turn),
        patch.object(ds, "render_cropped", return_value=((796, 844, 396, 404), image)) as render,
    ):
        # Earlier patches contain the pivot in their rectangles only or
        # have no usable frame. Keep the first actual hit in scene order.
        gap = _patch()
        gap.uv0 = [[(0, 0), (1, 0), (0, 0.75)]]
        gap.points = gap.points[:1]
        collapsed = _patch()
        collapsed.uv0 = [[(0, 0), (1, 1), (0.5, 0.5)]]
        collapsed.points = collapsed.points[:1]
        edge_on = _patch()
        edge_on.towards_eye = (1, 0, 0)
        patches = [gap, collapsed, edge_on, p, _patch()]
        assert all(q.contains(500, 400) for q in patches)
        needles, removed = dd._needles(dash, p.window(), patches, 8000, 8000)
    assert needles[0]["patch"] is p
    assert removed == {7, 8} and render.call_args.kwargs["threshold"] == 0
    assert needles[0]["rgba"] is image
    assert np.allclose(needles[0]["rt"], [(498, 402), (498, 378), (502, 378), (502, 402)])
    plan = dd.DigitalPlan(4, 4, bytearray(64), needles=needles)
    [(gauge, cal)] = displays.dash_needles(plan, 3)
    assert gauge.pivot == p.point(500, 400) and cal.rest_deg == 0
    assert gauge.rest.subsections[0].needle_image is image
    expected = set()
    for vertex in gauge.rest.lod0_vertices:
        u, v = vertex.uv0
        np.testing.assert_allclose(vertex.position, p.point(498 + 4 * v, 402 - 24 * u, dd.NEEDLE_LIFT))
        expected.add(struct.pack("<4e", 0.125 + 0.5 * u, 0.25 + 0.125 * v, 2, 0))
    assert max(v.uv0[1] for v in gauge.rest.lod0_vertices) == 7 / 8
    place = SimpleNamespace(point=tuple, normal=tuple)
    uv = {id(gauge.rest.subsections[0]): (0.125, 0.25, 0.5, 0.125)}
    for stride in (16, 20):
        vertices, triangles = interior._needle_mesh("speed", gauge, cal, place, stride, None, None, uv)
        assert len(vertices) == len(expected)
        assert {v[8:16] for v in vertices} == expected
        assert len(triangles) == len(list(gauge.rest.subsections[0].triangles()))
    for mph, tip in [(0, (48, 8)), (90, (88, 48))]:
        frame = dd.preview(plan, mph, 0, 1, 8000, (476, 524, 376, 424), scale=2, label=False)
        assert frame.getpixel(tip) == (255, 0, 0)
        assert frame.getpixel((48, 48)) == (0, 255, 0)
        assert frame.getpixel((50, 10)) == (0, 0, 0)


def test_needle_uses_the_pivot_face_across_recesses_and_beyond_the_display():
    from dsfforza.convert.cockpit import displays

    # The empty bottom-right corner sits on a recessed triangle. The
    # diagonal shaft lies entirely on the front face (Shelby Omni pattern).
    p = _patch()
    p.points[0][1] = (0.2, 0, -0.71)
    image = np.zeros((8, 8, 4), np.uint8)
    for y in range(6):
        image[y, 5 - y] = (255, 0, 0, 255)
    rt = [(100, 200), (900, 200), (900, 600), (100, 600)]
    assert p.point(*rt[2])[2] == -0.71
    _, corners = dd._needle_frame(p, (300, 300), rt)
    np.testing.assert_allclose(corners[2], (0.2, 0, -0.7 + dd.NEEDLE_LIFT), atol=1e-15)
    assert dd._needle_frame(p, (901, 300), rt) is None
    section = displays._needle_section({"family": "speed", "patch": p, "rgba": image, "corners": corners}, 3)
    for vertex in section.lod0_vertices:
        u, v = vertex.uv0
        np.testing.assert_allclose(vertex.position, (0.2 * u, 0.1 * (1 - v), -0.7 + dd.NEEDLE_LIFT), atol=1e-15)

    # A tip outside the patch follows the same tangent frame. Even a
    # tilted pivot triangle cannot tilt the sprite out of its sweep plane.
    pivot = (700, 550)
    _, beyond = dd._needle_frame(p, pivot, [(1000, 700)])
    np.testing.assert_allclose(beyond[0], (0.225, -0.025, p.point(*pivot)[2] + dd.NEEDLE_LIFT))


def test_needle_pivot_on_edge_survives_rounded_barycentrics():
    p = dd.DisplayPatch(
        "interior",
        0,
        (0, 1, 0, 1),
        [[(0, 0, 0), (1, 0, 0), (0, 1, 0)]],
        [[(0, 0), (10 / dd.RT_W, 0), (0, 10 / dd.RT_H)]],
        (0, 0, 1),
    )
    assert p._locate(2, 0)[-1] < 0
    rt = [(0, 0), (10, 0), (10, 10), (0, 10)]
    assert dd._needle_frame(p, (2, 0), rt) is not None
    assert dd._needle_frame(p, (2, math.nextafter(8.0, 9.0)), rt) is None
    p.points[0][2] = (2, 0, 0)
    assert dd._needle_frame(p, (2, 0), rt) is None


def test_needle_pivot_uses_actual_face_when_both_sides_round_outside():
    p = _patch()
    p.transform = (0, 1, 0, 1)
    # Distinct depths and scales expose either a wrong anchor or a wrong basis.
    p.points[1] = [(0, 0, -0.6), (0.1, 0.1, -0.6), (0, 0.1, -0.6)]
    pivot = (89.60000000000001, 669.6)
    hit = p._locate(*pivot)
    assert hit[0] == 1 and min(hit[1:]) < 0
    anchor, corners = dd._needle_frame(p, pivot, [(0, 720), (1280, 0)])
    np.testing.assert_allclose(anchor, (0.014, 0.007, -0.7))
    np.testing.assert_allclose(corners, [(0, 0, -0.7 + dd.NEEDLE_LIFT), (0.2, 0.1, -0.7 + dd.NEEDLE_LIFT)], atol=1e-15)


def test_needle_geometry_covers_exact_texels_and_splits_shared_edges():
    # A ring with a hole, taper, disconnected pixels, a one-pixel diagonal
    # and both sides of the minimum-error coverage boundary.
    image = np.zeros((10, 12, 4), np.uint8)
    alpha = image[..., 3]
    alpha[:5, :5] = 255
    alpha[1:4, 1:4] = 0
    alpha[1:4, 5:8] = 128
    alpha[2, 8:] = 255
    alpha[5] = 127
    np.fill_diagonal(alpha[6:, 6:], 255)
    alpha[-1, 1] = 128
    uv, indices = dd.needle_geometry(image)
    points = uv * (12, 10)
    yy, xx = np.indices(alpha.shape) + 0.5
    centres = np.stack((xx, yy), axis=-1)
    filled = np.zeros(alpha.shape, dtype=bool)
    area = 0
    for a, b, c, ar, cr, br in np.reshape(indices, (-1, 6)):
        assert (a, b, c) == (ar, br, cr)
        p, q, r = points[[a, b, c]]
        basis = np.array([q - p, r - p])
        area += np.linalg.det(basis) / 2
        u, v = np.moveaxis((centres - p) @ np.linalg.inv(basis), -1, 0)
        filled |= (u >= 0) & (v >= 0) & (u + v <= 1)
        for start, end in ((p, q), (q, r), (r, p)):
            delta = end - start
            on_line = (points - start) @ (delta[1], -delta[0]) == 0
            between = ((points - start) * (points - end)).sum(axis=1) < 0
            assert not (on_line & between).any()
    np.testing.assert_array_equal(filled, alpha >= 128)
    assert math.isclose(area, filled.sum())


def test_needle_texture_writes_only_rgb_and_separates_mips():
    from dsfforza.convert.cockpit.interior import _needle_atlas
    from dsfforza.formats import dds, xds

    red = np.zeros((17, 63, 4), np.uint8)
    red[:8, :] = (255, 0, 0, 255)
    green = np.full((16, 32, 4), (0, 255, 0, 255), np.uint8)
    blue = (0, 0, 255, 255)
    template = dds.dds_header(512, 512, 10, fourcc=b"DXT5")
    blob, uv = _needle_atlas({1: red, 2: green}, {3: blue}, template)
    assert blob[84:88] == b"DXT1"
    assert int.from_bytes(blob[28:32], "little") == dds.DEFAULT_MIPS
    assert int.from_bytes(blob[20:24], "little") == 128 * 128 // 2
    width, height, _ = dds.decode_dds(blob)
    offset = dds.DDS_HEADER_SIZE
    for _ in range(dds.DEFAULT_MIPS):
        end = offset + width * height // 2
        raw = xds.decode_rgba(blob[offset:end], width, height, b"DXT1")
        a = np.frombuffer(raw, np.uint8).reshape(height, width, 4)
        for key, colour in [(1, (255, 0, 0, 255)), (2, (0, 255, 0, 255)), (3, blue)]:
            u, v, du, _ = uv[key]
            x, y = int(u * width), int(v * height)
            assert tuple(a[y, x]) == colour
            if du:
                assert tuple(a[y - 1, x]) == tuple(a[y, x - 1]) == colour
        offset, width, height = end, width // 2, height // 2
    assert offset == len(blob)


def test_thin_needle_keeps_rgb_in_faint_edges_and_partial_bc1_blocks():
    from dsfforza.convert.cockpit.interior import _needle_atlas, _needle_mip
    from dsfforza.formats import dds, xds

    # A single covered column touches both a partial BC1 block and a
    # fully transparent neighbouring block. Neither may pull in black.
    image = np.full((32, 1, 4), (255, 0, 0, 255), np.uint8)
    blob, uv = _needle_atlas({1: image}, {}, b"")
    width, height, _ = dds.decode_dds(blob)
    offset = dds.DDS_HEADER_SIZE
    for _ in range(dds.DEFAULT_MIPS):
        end = offset + width * height // 2
        raw = xds.decode_rgba(blob[offset:end], width, height, b"DXT1")
        a = np.frombuffer(raw, np.uint8).reshape(height, width, 4)
        u, v, _, _ = uv[1]
        x, y = int(u * width), int(v * height)
        assert np.all(a[y, x - 1 : x + 2, :3] == (255, 0, 0))
        assert np.all(a[..., 3] == 255)
        offset, width, height = end, width // 2, height // 2
    for alpha in range(1, 9):
        sums = np.zeros((4, 4, 4), np.uint32)
        sums[0, 0] = np.array([23, 191, 77, 1]) * alpha
        mip = _needle_mip(sums, 1)
        assert np.all(mip[..., :3] == (23, 191, 77))
        assert np.array_equal(mip[..., 3], sums[..., 3])


def test_needle_material_retargets_only_for_sprites_and_keeps_rotated_companion():
    import struct
    from types import SimpleNamespace
    from unittest.mock import patch

    from dsfforza.convert import dsf_materials as dm
    from dsfforza.convert import forza2dsf
    from dsfforza.convert.cockpit import displays, interior
    from dsfforza.formats.chnk import Entry, child

    def entry(tag, data=b"", children=None):
        return Entry(tag, 0, len(data), 0, 0, None, children=children, payload=data)

    mats = SimpleNamespace(needles=b"my_dials", texture=b"my_atlas")
    param = struct.pack("<32s16sI", b"g_texDiffuseMap", mats.texture, 9)
    maco = entry(
        "MACO",
        children=[
            entry("MAHE", mats.needles),
            entry("MATX", b"Host_Dials.matxml"),
            entry("MARC", children=[entry("MARP", param)]),
        ],
    )
    texc = entry("TEXC", children=[entry("DXTC", b"old"), entry("UIDC", mats.texture)])
    children = [texc, maco]
    builder = forza2dsf.Builder(b"test")
    normal = (0, 0, 1)
    quad = ([(1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 0)], normal)
    rest = displays._dial_section("tach_min", 3, {"plastic": [quad]})
    rest.lod0_vertices[0].uv0 = (math.nan, math.inf)  # unused for a flat swatch
    native = SimpleNamespace(rest=rest, normal=normal, pivot=(0, 0, 0))
    gauges = {"tach": native}
    colour = (0, 0, 255, 255)
    args = (None, children, texc, b"", mats, builder, gauges, None)
    with patch.object(interior, "_needle_colour", return_value=colour):
        assert interior._prepare_needles(*args) == ({("needle", *colour): colour}, {})
        assert builder.counter == 0 and children == [texc, maco]
        sprite = displays._dial_section("speed_min", 3, {"dsf_needle": [quad]})
        sprite.subsections[0].needle_image = np.full((8, 8, 4), 255, np.uint8)
        gauges["speed"] = SimpleNamespace(rest=sprite)
        solids, uvs = interior._prepare_needles(*args)
    assert not solids and builder.counter == 1 and len(children) == 3
    uid = child(children[2], "UIDC").payload
    assert dm.material_info(None, children[1])["textures"] == {uid}
    assert dm.material_info(None, maco)["textures"] == {mats.texture}
    assert child(texc, "DXTC").payload == b"old"
    assert forza2dsf.Builder(builder.uid_prefix, counter=builder.counter).new_uid() != uid
    place = SimpleNamespace(point=tuple, normal=tuple)
    cal = SimpleNamespace(rest_deg=90)
    verts, _ = interior._needle_mesh("tach", native, cal, place, 20, None, None, uvs)
    assert struct.unpack_from("<3h", verts[0]) == (0, forza2dsf.POSITION_SCALE, 0)
    u, v, du, dv = uvs[id(rest.subsections[0])]
    assert du == dv == 0
    assert {struct.unpack_from("<4e", vert, 8) for vert in verts} == {(u, v, 1, 0)}


def test_preview_draws_the_cells_the_engine_picks():
    # One digit quad over cell 0 of a strip: the engine's offset shows cell digit + 1.
    W, H = 64, 512
    plan = dd.DigitalPlan(W, H, bytearray(W * H * 4))
    pitch = dd.DIGIT_PITCH * H
    for k in range(11):
        plan.fill(0, round(k * pitch) + 2, 8, round((k + 1) * pitch) - 2, (k * 20, 0, 0, 255))
    q = dd.Quad([(0, 0, 0)] * 4, [(0, 40 / H), (8 / W, 40 / H), (8 / W, 4 / H), (0, 4 / H)], dd.SPEED_DIGITS[0])
    q.rt = [(0, 10), (10, 10), (10, 0), (0, 0)]
    plan.quads.append(q)
    for mph in (3, 7):
        img = np.asarray(dd.preview(plan, mph, 0, 1, 7000, window=(0, 10, 0, 10), label=False))
        assert tuple(img[6, 6]) == ((mph + 1) * 20, 0, 0)


def _slanted_bar():
    # A slanted bar of radial-ish stripes 1 px wide, 3 px apart (the S2000's arc): each rpm
    # step lights a parallelogram of it.
    yy, xx = np.mgrid[0:60, 0:300]
    band = (yy > 0.15 * xx - 5) & (yy < 0.15 * xx + 20)
    stripe = (xx + yy // 4) % 3 == 0
    steps = np.where(band & stripe, (xx + yy) // 9, -1)
    ev_step = np.stack([steps, np.full_like(steps, -1)])
    ev_col = np.zeros((2, 60, 300, 3), np.float32)
    ev_col[0][steps >= 0] = (1.0, 0.4, 0.0)
    base = np.zeros((60, 300, 3), np.float32)
    return base, ev_step, ev_col


def test_bar_cells_are_coarse_and_smooth():
    # Stripes finer than a cell become one flat colour per cell, not stripes: the cells
    # inside the bar all light, at about the stripes' mean (a third of the lit colour).
    base, ev_step, ev_col = _slanted_bar()
    shown = np.ones(base.shape[:2], bool)
    _rest, colours, steps, drawn = dd.bar_cells(base, ev_step, ev_col, shown, 6)
    assert steps.shape == (2, 10, 50) and drawn.sum() > 60
    inner = drawn.copy()
    inner[1:-1, 1:-1] &= drawn[:-2, 1:-1] & drawn[2:, 1:-1] & drawn[1:-1, :-2] & drawn[1:-1, 2:]
    red = colours[0][..., 0][inner & np.pad(np.ones((8, 48), bool), 1)]
    assert len(red) and abs(red.mean() - 1 / 3) < 0.08 and red.std() < 0.05
    assert (steps[1] == -1).all() and (steps[0][drawn] >= 0).all()
    # off the displays nothing is drawn, and the blur takes no colour from there
    shown[:, 150:] = False
    _, colours2, _, drawn2 = dd.bar_cells(base, ev_step, ev_col, shown, 6)
    assert not drawn2[:, 25:].any()
    assert np.allclose(colours2[0][:, :20], colours[0][:, :20], atol=1e-4)


def test_lights_and_segments_are_one_piece_each():
    # Round shift lights on display triangles of their own (the Zonda Cinque's): every cell
    # round them is mostly off the display, so each light is one piece over its convex
    # hull (round, not a box), on the display and over nothing else.
    yy, xx = np.mgrid[0:40, 0:120]
    shown = np.zeros((40, 120), bool)
    steps = np.full((40, 120), -1)
    for k, cx in enumerate((20, 60, 100)):
        light = (xx - cx) ** 2 + (yy - 20) ** 2 <= 8**2
        shown |= light
        steps[light] = k
    ev_step = np.stack([steps, np.full_like(steps, -1)])
    ev_col = np.zeros((2, 40, 120, 3), np.float32)
    ev_col[0][steps >= 0] = (0.1, 0.9, 0.1)
    base = np.zeros((40, 120, 3), np.float32)
    _, _, _, drawn = dd.bar_cells(base, ev_step, ev_col, shown, 10)
    assert not drawn.any()
    detail = np.zeros((40, 120), bool)
    pieces, covered = dd.bar_segments(base, ev_step, ev_col, shown, detail, 10)
    assert [p[3][0] for p in pieces] == [0, 1, 2]
    for outline, rest, colours, _ in pieces:
        assert abs(dd._area(outline) - np.pi * 8**2) < 0.15 * np.pi * 8**2  # a disc, not its box
        assert colours[0][1] > 0.85 and rest.max() == 0
    assert not (covered & ~shown).sum() > 0.05 * covered.sum()
    # a segment the cells must stay off: no cell over a covered pixel
    _, _, _, drawn = dd.bar_cells(base, ev_step, ev_col, np.ones((40, 120), bool), 10, covered)
    assert not drawn.any()


def test_a_bar_along_a_display_edge_leaves_no_slivers():
    # A bar whose lower rows run off the display: what the cells leave becomes edge
    # pieces of a cell or more a side, or nothing.
    base, ev_step, ev_col = _slanted_bar()
    shown = np.ones(base.shape[:2], bool)
    shown[33:, :] = False
    ev_step[:, ~shown] = -1
    _, _, _, drawn = dd.bar_cells(base, ev_step, ev_col, shown, 6)
    in_cell = np.repeat(np.repeat(drawn, 6, 0), 6, 1)[:60, :300]
    for (x0, x1, y0, y1), *_ in dd.edge_pieces(base, ev_step, ev_col, shown, in_cell, 6):
        assert min(x1 - x0, y1 - y0) >= 6 and not in_cell[y0:y1, x0:x1].any()
        assert shown[y0:y1, x0:x1].mean() >= dd.EDGE_SHOWN


def test_bar_pieces_are_watertight_and_never_overlap():
    # Runs of cells along rows, with every neighbour's ends on their top and bottom edges:
    # no T-junction (a vertex rounded off its neighbour's edge opens a crack), no overlap.
    rng = np.random.default_rng(3)
    drawn = rng.random((12, 30)) > 0.2
    step = rng.integers(0, 4, (12, 30))
    column = rng.integers(0, 2, (12, 30))
    rows = dd.cell_runs(step, column, drawn)
    cover = np.zeros(drawn.shape, int)
    edges = {}  # (y, x0, x1) of every vertex-to-vertex segment along a row line -> count
    for i, row in enumerate(rows):
        for run in row:
            j0, j1, k, c = run
            assert (step[i, j0:j1] == k).all() and (column[i, j0:j1] == c).all()
            cover[i, j0:j1] += 1
            top, bottom = dd.run_outline(rows, i, run)
            tris = dd.zipper(top, bottom)
            pts = [(x, i) for x in top] + [(x, i + 1) for x in bottom]
            area = sum(
                abs(
                    (pts[b][0] - pts[a][0]) * (pts[c][1] - pts[a][1])
                    - (pts[c][0] - pts[a][0]) * (pts[b][1] - pts[a][1])
                )
                / 2
                for a, b, c in tris
            )
            assert abs(area - (j1 - j0)) < 1e-9  # the triangles tile the run, none degenerate
            assert all(len({pts[a], pts[b], pts[c]}) == 3 for a, b, c in tris)
            for y, chain in ((i, top), (i + 1, bottom)):
                for x0, x1 in itertools.pairwise(chain):
                    edges[(y, x0, x1)] = edges.get((y, x0, x1), 0) + 1
    assert (cover == drawn).all()
    # where two pieces meet along a row line, they cut it at the same vertices
    for (y, x0, x1), n in edges.items():
        if 0 < y < drawn.shape[0] and drawn[y - 1, x0] and drawn[y, x0]:
            assert n == 2, (y, x0, x1)


def test_pixel_size():
    assert abs(dd.pixel_size([_patch()]) - 0.2 / 800) < 1e-9


def test_live_quads_stay_on_the_display():
    # A round-ish display: its window's corners are off the triangles.
    p = _patch()
    p.uv0 = [p.uv0[0]]  # only the lower right triangle
    p.points = [p.points[0]]
    assert p.covers(800, 550) and not p.covers(150, 250)
    shown = dd.coverage([p], (100, 900, 200, 600), 800, 400)
    assert shown[350, 700] and not shown[50, 50]


def test_overlapping_digit_slots_meet_half_way():
    spans = dd._shown_spans([(20, 40, 0, 10), (0, 24, 0, 10), (38, 60, 0, 10)])
    assert spans == [(22.0, 39.0), (0, 22.0), (39.0, 60)]


def test_digit_cells_keep_to_the_display():
    # A display whose top edge slants down to the right: a cell over the edge loses the
    # rows above it (they would draw the black outside over the bezel).
    shown = np.zeros((40, 40), bool)
    for x in range(40):
        shown[10 + x // 4 :, x] = True
    (x0, x1), (y0, y1) = dd._shown_box(shown, (4.0, 12.0, 0.0, 30.0))
    assert (x0, x1) == (4.0, 12.0) and y0 == 12 and y1 == 30.0
    assert shown[int(y0) :, 4:12].all()


def test_sloped_edge_keeps_partial_digits_even_with_centre_outside():
    patch = _patch()
    patch.uv0 = patch.uv0[:1]
    patch.points = patch.points[:1]
    # Triangle bottom-right of y=650-x/2. Only a corner of this cell is on screen.
    box = (400, 500, 350, 425)
    slot = dd.SPEED_DIGITS[0]
    digs = [(*box, (0, 0, 1, 1), slot)]
    plan = dd.DigitalPlan(512, 512, bytearray())
    dd._emit_partitioned_quads(plan, [patch], digs, [], {}, 1, lambda x, y: (x, y))
    cells = [q for q in plan.quads if q.slot == slot]
    assert abs(sum(abs(dd._poly_area(q.rt)) for q in cells) - 625) < 1e-6
    for q in cells:
        assert all(y >= 650 - x / 2 - 1e-7 for x, y in q.rt)


def test_contract_speed_units_override_labels():
    dash = object.__new__(ds.Dash)
    assert ds.F["LIST_SPEED_UNIT"] == 0x447E03
    dash.fbf = {"objects": [anark.Obj(1, 1, "mph", 0, {})]}
    dash.contract = {0x447E03: (0x88, (1).to_bytes(4, "big"))}
    assert dd.speed_units(dash) == "kmh"
    dash.fbf = {"objects": [anark.Obj(1, 1, "km/h", 0, {})]}
    dash.contract = {0x447E03: (0x88, bytes(4))}
    assert dd.speed_units(dash) == "mph"
    dash.contract = {}
    assert dd.speed_units(dash) == "kmh"


def test_group_flash_and_child_progress_must_have_a_constant_factor():
    from types import SimpleNamespace

    from dsfforza.convert import dash_tracks as dt

    # HON_CivicSi_12 has a group-level FLASH and per-LED PROGRESS.
    full = dt.Slide(250, ((0, 100, 0, 0, 0, 0),))
    pulse = dt.Slide(250, ((0, 100, 0, 80, 0, 70), (125, 50, 0, 70, 0, 80), (250, 100, 0, -1, 0, -1)))
    dash = SimpleNamespace(
        E=[SimpleNamespace(id=i) for i in (0, 1)],
        objs={0: SimpleNamespace(type=0), 1: SimpleNamespace(type=4)},
        children={0: [1]},
    )
    curves = {0: {"PROGRESS": full, "FLASH": pulse}, 1: {"PROGRESS": pulse, "FLASH": full}}
    assert dt._flatten_groups(dash, curves) == {1: {"PROGRESS": pulse, "FLASH": pulse}}
    curves = {0: {"PROGRESS": full, "FLASH": pulse}, 1: {"PROGRESS": pulse, "FLASH": pulse}}
    assert dt._flatten_groups(dash, curves) == {}


def test_flash_holding_rgb_endpoint_requires_matching_values():
    from types import SimpleNamespace

    from dsfforza.convert import dash_tracks as dt

    # A constant FLASH is an authored hold, including the colour of every channel.
    tracks = []
    for target in (255, 218, 87):
        diff = target - 255
        tracks.append(((0, 255, 0, 255 + diff / 3, 0, 255 + 2 * diff / 3), (100, target, 0, -1, 0, -1)))
    tracks.extend([((0, colour, 0, -1, 0, -1),) for colour in (255, 218, 87)])
    channels = [ds.P[k] for k in ("diffuse.r", "diffuse.g", "diffuse.b")] * 2
    bgf = {"tracks": [{"elem": 0, "prop": k, "keys": t} for k, t in zip(channels, tracks, strict=True)]}
    slides = [
        {"name": name, "dur": 100, "entries": [{"tracks": [(1, j) for j in range(i, i + 3)]}]}
        for i, name in ((0, "PROGRESS"), (3, "FLASH"))
    ]
    dash = SimpleNamespace(E=[SimpleNamespace(parent=42)], bgf=bgf, slides={1: slides})
    curve = dt._colour_tracks(dash, 1, 0)[42]
    assert curve.opacity(7201, 8000, 50) == 1
    bgf["tracks"][4]["keys"] = ((0, 219, 0, -1, 0, -1),)
    assert dt._colour_tracks(dash, 1, 0) == {}


def test_tach_strip_requires_a_tabular_right_aligned_integer():
    from types import SimpleNamespace

    dash = object.__new__(ds.Dash)
    assert ds.F["LIST_TACH_UNIT"] == 0xB664B0
    dash.E = [SimpleNamespace(id=1)]
    dash.objs = {1: SimpleNamespace(props={"halign": 2, "font": "dg1"})}
    values = {}
    dash.props = lambda _: (values, True)
    font = SimpleNamespace(glyphs={ord(c): SimpleNamespace(advance=1) for c in "0123456789"})
    dash.assets = SimpleNamespace(font=lambda _: font)
    dash.contract = {0xB664B0: (0x8E, bytes(4))}
    assert dd._supports_tach_digits(dash, 0)
    for alignment in (0, 1):
        values["horzalign"] = alignment
        assert not dd._supports_tach_digits(dash, 0)
    values.clear()
    font.glyphs[ord("1")].advance = 0.5
    assert not dd._supports_tach_digits(dash, 0)
    font.glyphs[ord("1")].advance = 1
    dash.contract[0xB664B0] = (0x8E, (1).to_bytes(4, "big"))
    assert not dd._supports_tach_digits(dash, 0)
    dash.contract.clear()
    assert not dd._supports_tach_digits(dash, 0)


def test_foreground_on_top_of_two_live_layers_and_premultiplied_filtering():
    from dsfforza.convert import dash_tracks as dt
    from dsfforza.convert import forza_materials as fm

    # A blue half-opacity panel, an opaque label and a transparent region.
    fg = ds.Canvas(ds.PRES_W, view=(0, 3, 0, 1), ss=1)
    fg.blend(0, 0, np.broadcast_to(np.float32([0, 0, 1]), (1, 3, 3)), np.float32([[0.5, 1.0, 0.0]]))
    base = fg.rgb.copy()
    ref = np.zeros_like(base)
    for colour, t in (([255, 0, 0], 0.3), ([0, 255, 0], 0.7)):
        image = np.full((1, 3, 4), [*colour, 255], np.uint8)
        dt._under_foreground(image, fg, np.s_[:, :])
        base += t * (image[:, :, :3] / 255 - base)
        ref += t * (np.array(colour) / 255 - ref)
    assert np.allclose(base, fg.rgb + (1 - fg.alpha[:, :, None]) * ref, atol=1 / 255)
    # A bilinear midpoint across white/transparent must give 1/2, not 1/4.
    src = np.uint8([[[255, 255, 255, 255], [0, 0, 0, 0]]])
    tile = dt._filtered_tile(src, (2, 1)).astype(np.float32) / 255
    tile[:, :, :3] = fm.srgb_to_linear(tile[:, :, :3])
    assert np.allclose(dd._sample(tile, np.array([1.0]), np.array([0.5])), 0.5)


def test_live_preview_matches_canvas_and_honours_layer_range_and_rpm_clamp():
    from dsfforza.convert import dash_tracks as dt

    # Alpha in the artwork is control data. Only layer alpha affects RGB.
    plan = dd.DigitalPlan(8, 8, bytearray(8 * 8 * 4))
    plan.fill(4, 0, 8, 8, (255, 255, 255, 255))
    slot = (-1, 0)  # only layer zero
    rt = [(0, 0), (4, 0), (4, 4), (0, 4)]
    q = dd.Quad([(0, 0, 0)] * 4, dd._face_uvs(rt, slot, None, lambda _x, _y: (0.25, 0.5)), slot)
    q.rt = rt
    plan.quads.append(q)
    plan.layers = [((0, 4, 0, 4), (5, 7, 1, 7), 0), ((0, 4, 0, 4), (1, 3, 1, 7), 1)]
    ramp = dt.Slide(100, ((0, 0, 0, 0, 0, 100), (100, 100, 0, -1, 0, -1)))
    plan.tracks = [dt.Track(ramp, None, 8000), dt.Track(ramp, None, 4000)]
    img = np.asarray(dd.preview(plan, 0, 8000, 1, 4000, window=(0, 4, 0, 4), label=False))
    # Xenos EDRAM E = 0.5 -> L = 0.25 -> DSF sRGB round(255 * linear_to_srgb(0.25)) = 137.
    assert np.allclose(img[2, 2], 137, atol=1)
    assert plan.tracks[0].opacity(8000, 4000, 0) == 0.5
    assert plan.tracks[0].opacity(0, 8000, 0, rpm_floor=4000) == 0.5


def test_sampled_bar_layer_audit_counts_runs_and_segments_but_not_touching_edges():
    layers = [((10, 20, 30, 40), (1, 2, 3, 4), 0)]
    rows = {(30, 35): [(0, 10, 0.1, 0.2), (15, 25, 0.3, 0.4)]}
    segs = [([[(9, 29), (12, 32), (9, 35)]], 0.6, 0.7)]
    assert dd._bar_layer_overlaps(layers, segs, rows) == 2
    assert dd._bar_layer_overlaps(layers, [], {(40, 45): rows[30, 35]}) == 0
    assert dd._bar_layer_overlaps([], segs, rows) == 0


def test_digit_with_live_layer_keeps_strip_channel_and_half_precision_scene_xy():
    from dsfforza.convert import dash_tracks as dt

    rt = [(1050.5, 300), (1060, 300), (1060, 310), (1050.5, 310)]
    rect = (1050, 1060, 300, 310)
    layers = [(rect, (5, 7, 1, 7), 0)]
    slot = dd.GEAR
    uv = dd._face_uvs(rt, slot, (rect, (0.25, 0, 0.25, 0)), None, layers)
    q = dd.Quad([(0, 0, 0)] * 4, uv, slot)
    q.rt = rt
    channel, last = divmod(-dd._position_w(q, len(layers)) - 16385, 128)
    assert channel == 20 and last == 0
    assert float(np.float16(uv[0][2])) + dd.RT_W / 2 == 1050.5
    plan = dd.DigitalPlan(8, 8, bytearray(8 * 8 * 4), quads=[q], layers=layers)
    plan.fill(0, 2, 4, 5, (255, 0, 0, 255))
    plan.fill(4, 0, 8, 8, (0, 255, 0, 255))
    plan.tracks = [dt.Track(dt.Slide(100, ((0, 50, 0, 0, 0, 0),)), None, 8000)]
    image = dd.preview(plan, 0, 4000, 3, 8000, window=rect, label=False)
    # Xenos EDRAM E = (0.5, 0.5, 0) -> L = (0.25, 0.25, 0) -> DSF sRGB (137, 137, 0).
    assert np.allclose(np.asarray(image)[5, 5], (137, 137, 0), atol=1)


def test_material_rgb_track_requires_a_common_curve():
    from dsfforza.convert import dash_tracks as dt

    # FER_599XX_10 first white tick. The red end ticks have zero G/B.
    red = ((0, 0, 0, 85, 0, 170), (4, 255, 0, -1, 0, -1))
    black = ((0, 0, 0, 0, 0, 0), (4, 0, 0, -1, 0, -1))
    spec = {"dur": 6500}
    ramp = dt._ramp_slide(spec, {"r": red, "g": black, "b": black})
    assert ramp == dt._ramp_slide(spec, dict.fromkeys("rgb", red))
    assert math.isclose(ds.track_value(ramp.keys, 2), 50.0)
    assert ds.track_value(ramp.keys, 4) == 100
    other = ((0, 0, 0, 0, 0, 170), red[1])
    assert dt._ramp_slide(spec, {"r": red, "g": other, "b": red}) is None


def test_live_tracks_survive_dxt5_and_bilinear_fetch():
    for size in (512, 2048):
        _check_live_tracks(size)


def _check_live_tracks(size):
    import io
    import struct

    from PIL import Image

    from dsfforza.convert import dash_tracks as dt

    keys = ((0, 0, 0, 33.25, 0, 81.25), (999, 100, 0, -1, 0, -1))
    progress = dt.Slide(1000, keys)
    flash = dt.Slide(600, ((0, 100, 0, 100, 0, 0), (200, 0, 0, -1, 0, -1)))
    shift = dt.Track(progress, flash, 0)
    tach = dt.Track(progress, None, 12000)
    assert shift.opacity(7200, 8000, 200) == 1
    assert shift.opacity(7201, 8000, 200) == 0
    assert shift.opacity(7201, 8000, 600) == 1
    assert tach.opacity(11988, 12000, 0) == 1
    plan = dd.DigitalPlan(size, size, bytearray(size * size * 4))
    layers = dt.Layers(tracks=[shift, tach])
    for j in range(128):
        layers.boxes.append(((j, j + 2, 513, 515), j % 2))
        layers.images.append(np.full((2, 2, 4), 255, np.uint8))
    _, tiles = layers.layout(size, size, (0, 129, 513, 515))
    digs = []
    layers.encode(plan, tiles, digs)
    blob = dd.dxt5_dds(size, size, plan.rgba)
    assert struct.unpack_from("<I", blob, 28)[0] == 1
    alpha = np.asarray(Image.open(io.BytesIO(blob)))[:, :, 3]
    for i, (box, index) in enumerate(layers.boxes):
        # HLSL field() samples (2*k+1,4*row+2) in texel space. All
        # four taps are in bounds even for byte 127 of the final record.
        x, y = (i % 2) * 256, (i // 2) * 4
        taps = alpha[y + 1 : y + 3, x : x + 256].reshape(2, 128, 2)
        expected = bytearray(layers.tracks[index].pack())
        struct.pack_into("<4H", expected, 52, *box)
        struct.pack_into("<4H", expected, 116, *tiles[i])
        assert np.all(taps == np.frombuffer(expected, np.uint8)[None, :, None])
        assert abs(struct.unpack_from("<H", expected, 7)[0] / 65535 - 0.3325) <= 0.5 / 65535
    assert digs[0][-1] == (-129, 0)  # First overlaps the next layer only.
    assert digs[-1][-1] == (-(1 + 126 + 128 * 127), 0)
    layers.boxes.append(layers.boxes[0])
    with np.testing.assert_raises(ValueError):
        layers.encode(plan, tiles, [])


def test_tach_guards_stop_at_neighbours_and_leave_overlaps_and_digits_alone():
    from dsfforza.convert import dash_tracks as dt

    slide = dt.Slide(1, ((0, 100, 0, 0, 0, 0),))
    tracks = [dt.Track(slide, None, 12000), dt.Track(slide, slide, 0)]
    boxes = [((2, 4, 2, 8), 0), ((8, 10, 2, 8), 0), ((12, 14, 12, 14), 1)]
    assert list(dt._guard_boxes(boxes, tracks, [])) == [(0, 6, 0, 10), (6, 12, 0, 10), (12, 14, 12, 14)]
    # A digit at x=5 changes only the raster clearance. The two tach
    # layers overlap in the second case, retaining the painter-order path.
    assert next(dt._guard_boxes(boxes, tracks, [(5, 6, 2, 8)])) == (1.5, 4.5, 1.5, 8.5)
    boxes.append(((3, 5, 2, 8), 0))
    assert next(dt._guard_boxes(boxes, tracks, [])) == boxes[0][0]


def test_hd_tach_integrates_displaced_tick_in_linear_light():
    from dsfforza.convert import dash_tracks as dt

    size = 2048
    plan = dd.DigitalPlan(size, size, bytearray(size * size * 4))
    track = dt.Track(dt.Slide(1, ((0, 100, 0, 0, 0, 0),)), None, 12000)
    layers = dt.Layers()
    for x in (2, 8):
        layers.add((x, x + 2, 2, 10), track, np.full((8, 2, 4), 255, np.uint8))
    digs = []
    layers.encode(plan, {0: (1, 3, 21, 29), 1: (5, 7, 21, 29)}, digs, coverage=True)
    assert digs[0][:4] == (0, 6, 0, 12)
    assert plan.layers[0][0] == (2, 4, 2, 10)
    tex = np.frombuffer(plan.rgba, np.uint8).reshape(size, size, 4) / np.float32(255)
    assert np.all(tex[:4, 120:122, 3] == 1)
    # Two adjacent screen pixel centres miss a two-unit tick. Their
    # four-unit footprints still receive one unit each. Opacity zero
    # leaves the base intact and changing phase conserves total energy.
    for phase in (0, 0.25, 0.5, 1):
        rx = np.array([1, 5]) + phase
        texel = np.zeros((2, 4))
        dd._live_rgb(plan, (-1, 0), tex, texel, rx, np.full(2, 6), [0], (4, 4))
        assert not texel.any()
        dd._live_rgb(plan, (-1, 0), tex, texel, rx, np.full(2, 6), [1], (4, 4))
        np.testing.assert_allclose(texel[:, 0], [(1 + phase) / 4, (1 - phase) / 4], atol=1e-6)


def test_hd_cell_encoding_preserves_channels_and_clamps_digit_fetches():
    import struct

    from dsfforza.convert.dsf_common import Placement

    plan = dd.DigitalPlan(2048, 2048, bytearray())
    pts = [(0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0)]
    for slot in [dd.STATIC, *dd.SPEED_DIGITS, *dd.KMH_DIGITS, *dd.TACH_DIGITS]:
        plan.quads = [dd.Quad(pts, [(0, 0)] * 4, slot)]
        width, edge = (1220, 819) if slot == dd.STATIC else (60, 1988)
        plan.filter_cells[slot] = (width, edge)
        verts, _ = dd.vertices(plan, Placement(0, 0), dd.VANILLA_STRIDE)
        for raw in verts:
            _, _, _, w, _, _, group, comp = struct.unpack("<4h4e", raw)
            assert w == width and (group, int(comp)) == slot
            assert (comp % 1) * plan.width == edge
    # Last column, lower strip, digit 9. Every neighbouring cell is white.
    tex = np.ones((2048, 2048, 4), np.uint8)
    row = 1024 + 10 * 92
    tex[row + 2 : row + 90, 1990:2046] = 0
    result = dd._cell_sample(
        plan, tex, (4, 3), 10 * dd.TACH_PITCH, np.array([2046]), np.array([row + 2]), np.eye(2) * 32
    )
    assert not result.any()


def test_texture_files():
    import struct

    rgba = bytearray(range(256)) * 64  # 64 x 64 texels
    dxt = dd.dxt5_dds(64, 64, rgba)
    assert dxt[84:88] == b"DXT5" and len(dxt) == 128 + 64 * 64
    # Driver.exe parse_dds_header (0xbc017e) reads dwCaps bit 15 (0x8000) -> D3DSAMP_SRGBTEXTURE.
    (caps,) = struct.unpack_from("<I", dxt, 0x6C)
    assert caps & dd.DDS_CAPS_SRGB


def test_bar_column_uv_bounds_and_dxt5_block_alignment():
    for height in (512, 2048):
        y_lit = int(math.ceil(dd.BAR_LIT_FROM * height))
        assert y_lit % 4 == 0
        v = float(np.float16(dd.bar_v(0.5, height)))
        assert v >= 1.0 / height
        assert v + 0.5 >= (y_lit + 1.0) / height


def test_dash_number_uses_contract_type_bits():
    import struct

    dash = object.__new__(ds.Dash)
    # 3-bit type tag (top >> 3) & 7: 1 = signed int32, 3 = float32
    # (FM4 0x82aa6df4 / FH1 0x82f2683c shift bits 27..29 -> bits 2..4; getters mask 0x1c).
    dash.contract = {
        ds.F["TACH_MAX"]: (0x88, struct.pack(">i", 0x02000000)),  # large int >= 2^24 (kind 1)
        ds.F["SPEED_MAX"]: (0xC8, struct.pack(">i", -50)),  # bit 6 set -> still 3-bit kind 1
        ds.F["OIL_TEMP_MIN"]: (0x98, struct.pack(">f", 1e-40)),  # tiny float whose u32 < 2^24 (kind 3)
        ds.F["OIL_TEMP_MAX"]: (0xD8, struct.pack(">f", 100.0)),  # bit 6 set -> still 3-bit kind 3
        ds.F["WATER_TEMP_MIN"]: (0x98, struct.pack(">f", float("inf"))),  # non-finite -> 0.0
        ds.F["WATER_TEMP_MAX"]: (0xA8, struct.pack(">I", 12345)),  # non-numeric kind 5 -> 0.0
    }
    assert dash.number("TACH_MAX") == float(0x02000000)
    assert dash.number("SPEED_MAX") == -50.0
    assert abs(dash.number("OIL_TEMP_MIN") - 1e-40) < 1e-45
    assert abs(dash.number("OIL_TEMP_MAX") - 100.0) < 1e-4
    assert dash.number("WATER_TEMP_MIN") == 0.0
    assert dash.number("WATER_TEMP_MAX") == 0.0


def test_shift_lights_uses_redline_fraction_and_flash():
    # Confirmed-static FM4 0x82369a38 / FH1 0x826ae994: frac = rpm / (0.9 * redline); > 1.0 plays FLASH.
    dash = object.__new__(ds.Dash)
    dash.E = [
        anark.Elem(0, 0, 0, -1, 0, 0, 0, 0, 0, []),
        anark.Elem(1, 0, 0, 0, 1, 7, 0, 0, 0, []),
    ]
    dash.S = ["parent.Shift"]
    dash.objs = {1: anark.Obj(7, 1, "Shift", 0, {})}
    dash.nodes = {}
    dash.children = {0: [1]}
    dash.slides = {1: [{"name": "Master", "dur": 0}, {"name": "PROGRESS", "dur": 1000}, {"name": "FLASH", "dur": 600}]}
    dash.contract = {
        ds.F["TACH_MAX"]: (0x88, (10000).to_bytes(4, "big")),
        ds.F["METER_SHIFT_LIGHTS"]: (0xA8, (0).to_bytes(4, "big")),
    }
    dash.behaviours = {1: "SHIFT_LIGHTS"}
    dash.comp_state = {1: (1, 0.0)}
    dash.text_override = {}
    dash.log = []

    dash.apply_state(rpm=3600.0, redline=8000.0)
    assert dash.comp_state[1][0] == 1  # PROGRESS
    assert abs(dash.comp_state[1][1] - 500.0) < 1e-6  # 3600 / (0.9 * 8000) = 0.5 -> 500 ms

    dash.apply_state(rpm=7200.0, redline=8000.0)
    assert dash.comp_state[1] == (1, 1000.0)  # frac == 1.0 -> end of PROGRESS

    dash.apply_state(rpm=7201.0, redline=8000.0)
    assert dash.comp_state[1] == (2, 0)  # Enter FLASH at t=0
    dash.apply_state(rpm=7201, redline=8000, flash_ms=773)
    assert dash.comp_state[1] == (2, 173)


def test_vfont_concave_curves_and_header_metrics():
    # Concave curve triangle (x < 0 -> sign = -1): pos.x = |x|, inside where u*u - v >= 0.
    # Pure-exterior x < 0 AA fin (u = 0, v = 1 -> d = v - u^2 = +1 >= 0 everywhere) is dropped.
    verts = np.array(
        [
            # Convex curve (x > 0): (-1,1), (0,-1), (1,1) -> filled where u^2 - v <= 0 (near chord y=0)
            [0.05, 0.0, -1.0, 1.0],
            [0.25, 1.0, 0.0, -1.0],
            [0.45, 0.0, 1.0, 1.0],
            # Concave curve (x < 0): mirrors onto x in [0.55, 0.95], filled where u^2 - v >= 0 (near apex y=1)
            [-0.55, 0.0, -1.0, 1.0],
            [-0.75, 1.0, 0.0, -1.0],
            [-0.95, 0.0, 1.0, 1.0],
            # Pure-exterior AA fin (x < 0): u = 0, v >= 0 -> d = v >= 0 -> dropped
            [-0.10, 0.0, 0.0, 0.0],
            [-0.20, 0.5, 0.0, 1.0],
            [-0.30, 0.0, 0.0, 1.0],
        ],
        dtype=np.float32,
    )
    tris = np.array([[0, 1, 2], [3, 4, 5], [6, 7, 8]], dtype=np.int64)
    g = anark.Glyph(ord("0"), 1.0, verts, tris, (0.0, 0.0, 0.0))
    xy, _uv, kind = ds._glyph_triangles(g)
    assert len(xy) == 2 and (xy[..., 0] >= 0).all()
    assert kind.tolist() == [1, -1]  # convex +1, concave -1, exterior fin dropped

    # Rasterize both triangles: convex fills chord side (y near 0), concave fills apex side (y near 1)
    cov_pos = np.zeros((40, 40), dtype=np.float32)
    cov_neg = np.zeros((40, 40), dtype=np.float32)
    pts = np.array([[0.0, 0.0], [20.0, 40.0], [40.0, 0.0]], dtype=np.float64)
    uv = np.array([[-1.0, 1.0], [0.0, -1.0], [1.0, 1.0]], dtype=np.float32)
    ds._rasterize_curves_batch(cov_pos, pts[None], uv[None], sign=1)
    ds._rasterize_curves_batch(cov_neg, pts[None], uv[None], sign=-1)
    assert cov_pos[4, 20] == 1.0 and cov_pos[32, 20] == 0.0
    assert cov_neg[4, 20] == 0.0 and cov_neg[32, 20] == 1.0

    # Vertical alignment & space/missing-glyph advance from VFont header (FM4 0x8234c890 / 0x823557a0):
    # header[0]=0.25 space, header[1]=14.0 em height, header[9]=1500 asc, header[10]=-500 desc, header[12]=2000 em
    # -> asc=0.75, desc=-0.25 -> valign 0: -0.75, valign 1: -0.25, valign 2: +0.25
    hdr = (0.25, 14.0, 0.7, 8, 1500, 500, 1500, -500, 0, 1500, -500, 0, 2000, 32)
    vf = anark.VFont("test", {ord("0"): g}, hdr, 2000)

    class _Assets:
        def font(self, _name):
            return vf

    dash = object.__new__(ds.Dash)
    dash.assets = _Assets()
    obj = anark.Obj(4, 1, "T", 0, {"font": "test", "size": 100.0, "tracking": 0.0, "halign": 0, "valign": 1})
    m = np.eye(4, dtype=np.float64)
    # Check baseline y for valign = 0, 1, 2 using vertex y = 0.0 -> world y = baseline
    for va, want_y in ((0, -75.0), (1, -25.0), (2, 25.0)):
        tris_px, _, _ = ds._text_geometry(1.0, 0.0, 0.0, dash, m, "0", obj, {"vertalign": va})
        # tris_px[:, :, 1] = PRES_H/2 - (baseline + vy * size); for vertex 0 (vy=0), y_px = 360 - baseline
        assert abs((ds.PRES_H / 2 - tris_px[0, 0, 1]) - want_y) < 1e-4
    # Space uses header[0] = 0.25 -> " 0" shifts '0' right by 25.0; missing glyph '?' uses 10/14 * 100
    t0, _, _ = ds._text_geometry(1.0, 0.0, 0.0, dash, m, "0", obj, {})
    ts, _, _ = ds._text_geometry(1.0, 0.0, 0.0, dash, m, " 0", obj, {})
    tm, _, _ = ds._text_geometry(1.0, 0.0, 0.0, dash, m, "?0", obj, {})
    assert abs((ts[0, 0, 0] - t0[0, 0, 0]) - 25.0) < 1e-4
    assert abs((tm[0, 0, 0] - t0[0, 0, 0]) - (10.0 / 14.0) * 100.0) < 1e-3
    # Zero header[12] and zero font.em fall back to 2048 without ZeroDivisionError.
    vf_zero = anark.VFont("zero", {ord("0"): g}, (*hdr[:12], 0, 32), 0)
    vf_orig = vf
    dash.assets.font = lambda _name: vf_zero
    tz, _, _ = ds._text_geometry(1.0, 0.0, 0.0, dash, m, "0", obj, {})
    assert tz.shape == t0.shape and np.isfinite(tz).all()
    dash.assets.font = lambda _name: vf_orig


# --- dash_scene.sample_bilinear -----------------------------------------------------------


def _sample_bilinear_reference(tex, u, v):
    """The original four-gather form."""
    import numpy as np

    h, w = tex.shape[:2]
    x = np.clip(u, 0, 1) * w - 0.5
    y = np.clip(v, 0, 1) * h - 0.5
    xi = np.floor(x).astype(int)
    yi = np.floor(y).astype(int)
    fx = (x - xi)[..., None]
    fy = (y - yi)[..., None]
    x0, x1 = np.clip(xi, 0, w - 1), np.clip(xi + 1, 0, w - 1)
    y0, y1 = np.clip(yi, 0, h - 1), np.clip(yi + 1, 0, h - 1)
    return (
        tex[y0, x0] * (1 - fx) * (1 - fy)
        + tex[y0, x1] * fx * (1 - fy)
        + tex[y1, x0] * (1 - fx) * fy
        + tex[y1, x1] * fx * fy
    )


def test_sample_bilinear_matches_the_four_gathers():
    import numpy as np

    from dsfforza.convert import dash_scene

    rng = np.random.default_rng(11)
    for (h, w), shape, dtype in (
        ((32, 64), (5000,), np.float32),
        ((4, 16), (5000,), np.float32),
        ((16, 8), (40, 70), np.float64),
    ):
        tex = rng.random((h, w, 4), dtype=np.float32)
        u = (rng.random(shape) * 1.4 - 0.2).astype(dtype)
        v = (rng.random(shape) * 1.4 - 0.2).astype(dtype)
        u.flat[:6] = [0.0, 1.0, 0.5, -0.0, 1.0 / w, 1.5 / w]
        new, old = dash_scene.sample_bilinear(tex, u, v), _sample_bilinear_reference(tex, u, v)
        assert new.dtype == old.dtype and new.shape == old.shape and new.tobytes() == old.tobytes()
        clamped = dash_scene.sample_bilinear(tex, u, v, clamp=False)
        inside = ((u >= 0) & (u <= 1) & (v >= 0) & (v <= 1))[..., None]
        assert clamped.tobytes() == np.where(inside, old, 0.0).tobytes()


def test_cached_quads_draw_what_drawn_quads_draw():
    import numpy as np

    from dsfforza.convert import dash_scene

    rng = np.random.default_rng(12)
    textures = [rng.random((16, 32, 4), dtype=np.float32) for _ in range(2)]

    def quads():
        out = []
        for k in range(12):
            m = np.eye(4)
            m[:2, :2] = rng.uniform(-3, 3, (2, 2))
            m[3, :2] = rng.uniform(-400, 400, 2)
            tex = [None, textures[k % 2], ("xform", textures[0], (0.1, 0.0, 2.0, 1.0))][k % 3]
            out.append((m, [float(c) for c in rng.random(4)], float(rng.random()), tex))
        return out

    scene = quads()
    cache = dash_scene.QuadCache()
    for view in (None, (100, 700, 50, 400)):
        for _ in range(2):  # the second pass draws from the cache
            plain, cached = dash_scene.Canvas(320, 2, view), dash_scene.Canvas(320, 2, view, cache)
            for args in scene:
                plain.quad(*args)
                cached.quad(*args)
            assert plain.rgb.tobytes() == cached.rgb.tobytes() and plain.alpha.tobytes() == cached.alpha.tobytes()
    textures[1] = textures[1].copy()  # another texture object: not the cached quads
    scene = [
        (m, c, o, textures[1] if isinstance(t, np.ndarray) and t is not textures[0] else t) for m, c, o, t in scene
    ]
    plain, cached = dash_scene.Canvas(320, 2, None), dash_scene.Canvas(320, 2, None, cache)
    for args in scene:
        plain.quad(*args)
        cached.quad(*args)
    assert plain.rgb.tobytes() == cached.rgb.tobytes()
    assert cache.size == sum(dash_scene._layer_bytes(layer) for _, layer in cache.layers.values())


# --- blur, static_detail and Canvas.image equivalence ------------------------------------


def _blur_reference(a, weight, sigma: float):
    """The original: each shifted copy taken with np.take."""
    if sigma <= 0:
        return a
    r = int(math.ceil(3 * sigma))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2).astype(np.float32)
    num, den = a * weight[..., None], weight[..., None].astype(np.float32)
    for axis in (0, 1):
        pad = [(0, 0)] * 3
        pad[axis] = (r, r)
        pn, pd = np.pad(num, pad), np.pad(den, pad)
        n = a.shape[axis]
        num = sum(k[t] * np.take(pn, range(t, t + n), axis=axis) for t in range(2 * r + 1))
        den = sum(k[t] * np.take(pd, range(t, t + n), axis=axis) for t in range(2 * r + 1))
    return num / np.maximum(den, 1e-6)


def _static_detail_reference(base, ev_step, shown, c: int):
    """The original: the luminance blurred as three equal channels."""
    lum = base[..., :3] @ np.array([0.299, 0.587, 0.114], np.float32)
    lit = (ev_step[0] >= 0).astype(np.float32)
    near = _blur_reference((lum * lit)[..., None].repeat(3, -1), lit, 2.5 * c)[..., 0]
    seen = _blur_reference(lit[..., None].repeat(3, -1), np.ones_like(lit), 2.5 * c)[..., 0] > 0.01
    return shown & (ev_step[0] < 0) & seen & (np.abs(lum - near) >= dd.STATIC_DETAIL)


def _dash_scene(rng, h: int, w: int):
    base = rng.random((h, w, 4), dtype=np.float32)
    base[rng.random((h, w)) < 0.3] = 0.0
    ev_step = np.full((dd.CHANGES, h, w), -1, np.int32)
    lit = rng.random((h, w)) < 0.4
    ev_step[0][lit] = rng.integers(0, 40, lit.sum())
    shown = rng.random((h, w)) < 0.9
    return base, ev_step, shown


def test_blur_matches_np_take():
    rng = np.random.default_rng(1)
    for h, w, sigma in ((30, 50, 1.5), (64, 17, 4.0), (5, 90, 10.0), (40, 40, 0.0)):
        a = rng.random((h, w, 3), dtype=np.float32) - 0.25
        weight = (rng.random((h, w)) < 0.7).astype(np.float32)
        got, want = dd._blur(a, weight, sigma), _blur_reference(a, weight, sigma)
        assert got.dtype == want.dtype and got.tobytes() == want.tobytes()


def test_static_detail_matches_three_channels():
    rng = np.random.default_rng(2)
    for h, w, c in ((40, 120, 1), (60, 90, 4), (33, 71, 6)):
        base, ev_step, shown = _dash_scene(rng, h, w)
        assert (dd.static_detail(base, ev_step, shown, c) == _static_detail_reference(base, ev_step, shown, c)).all()


def _image_reference(canvas: ds.Canvas, *, alpha: bool):
    """The original: the whole canvas box-filtered."""
    from PIL import Image

    c = canvas
    img = c.rgb.reshape(c.H // c.ss, c.ss, c.W // c.ss, c.ss, 3).mean((1, 3))
    if not alpha:
        return Image.fromarray((np.clip(img, 0, 1) * 255 + 0.5).astype(np.uint8))
    a = c.alpha.reshape(c.H // c.ss, c.ss, c.W // c.ss, c.ss).mean((1, 3))
    rgb = np.where(a[..., None] > 1e-6, img / np.maximum(a[..., None], 1e-6), 0.0)
    out = np.concatenate([np.clip(rgb, 0, 1), np.clip(a, 0, 1)[..., None]], -1)
    return Image.fromarray((out * 255 + 0.5).astype(np.uint8), "RGBA")


def test_canvas_image_matches_the_whole_canvas():
    rng = np.random.default_rng(4)
    for case in range(60):
        ss = (1, 2, 4)[case % 3]
        canvas = ds.Canvas(int(rng.integers(40, 700)), ss)
        for _ in range(int(rng.integers(0, 5))):
            h, w = int(rng.integers(1, canvas.H + 1)), int(rng.integers(1, canvas.W + 1))
            if rng.random() < 0.4:
                h, w = int(rng.integers(1, 4)), int(rng.integers(1, 4))
            y0, x0 = int(rng.integers(0, canvas.H - h + 1)), int(rng.integers(0, canvas.W - w + 1))
            a = rng.random((h, w), dtype=np.float32) * (rng.random((h, w)) < 0.8)
            canvas.blend(y0, x0, rng.random((h, w, 3), dtype=np.float32) * 1.2, a.astype(np.float32))
        for alpha in (False, True):
            got, want = canvas.image(alpha), _image_reference(canvas, alpha=alpha)
            assert got.mode == want.mode and got.size == want.size and got.tobytes() == want.tobytes()


def test_display_patch_point_picks_frontmost_sheet():
    # Two sheets overlapping in UV0 (like HON_S2000_03's +2.09 mm lens overlay over its
    # backplate): back sheet listed first, front sheet second. point() must pick the front
    # sheet along towards_eye rather than stopping at the first containing triangle.
    t = (100 / 1280, 800 / 1280, 200 / 720, 400 / 720)
    uv = [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0)]
    back = [(0.0, 0.0, -0.700), (0.2, 0.0, -0.700), (0.2, 0.1, -0.700), (0.0, 0.1, -0.700)]
    front = [(0.0, 0.0, -0.698), (0.2, 0.0, -0.698), (0.2, 0.1, -0.698), (0.0, 0.1, -0.698)]
    tris = [(0, 1, 2), (0, 2, 3)]
    pts = [[back[i] for i in tr] for tr in tris] + [[front[i] for i in tr] for tr in tris]
    uvs = [[uv[i] for i in tr] for tr in tris] * 2
    p = dd.DisplayPatch("interior", 0, t, pts, uvs, (0.0, 0.0, 1.0))
    got = p.point(500.0, 400.0)
    assert abs(got[2] - (-0.698)) < 1e-9
    # Reversing towards_eye flips which sheet is frontmost.
    p_rev = dd.DisplayPatch("interior", 0, t, pts, uvs, (0.0, 0.0, -1.0))
    got_rev = p_rev.point(500.0, 400.0)
    assert abs(got_rev[2] - (-0.700)) < 1e-9


def test_coplanar_partition_has_no_overlap_and_exact_area():
    # Partition a planar display with a digit box, a convex RPM segment, and two rows of
    # RPM cell_runs: total area is conserved, layers never overlap, every triangle faces
    # towards_eye, and vertices() deduplicates and honours single_sided.
    from dsfforza.convert.dsf_common import Placement

    p = _patch()
    plan = dd.DigitalPlan(512, 512, bytearray(512 * 512 * 4))
    digs = [(400.0, 460.0, 350.0, 450.0, (0.8, 0.0, 0.9, 0.1), dd.SPEED_DIGITS[0])]
    segs = [([[(700.0, 260.0), (760.0, 260.0), (740.0, 310.0), (700.0, 310.0)]], 0.6, 0.45)]
    rows = {
        (240.0, 260.0): [(200.0, 320.0, 0.5, 0.4), (320.0, 500.0, 0.5, 0.35)],
        (260.0, 280.0): [(240.0, 440.0, 0.5, 0.3)],
    }
    dd._emit_partitioned_quads(plan, [p], digs, segs, rows, 20, lambda x, y: (x / 1280.0, y / 720.0))

    # Every quad sits coplanar on z = -0.7 and faces +z (towards_eye).
    total_area = 0.0
    tri_records = []
    for q in plan.quads:
        assert q.single_sided
        for pt in q.corners:
            assert abs(pt[2] - (-0.7)) < 1e-6
        for i, j, k in q.triangles():
            a, b, c = q.corners[i], q.corners[j], q.corners[k]
            nz = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
            assert nz >= -1e-12
            r0, r1, r2 = q.rt[i], q.rt[j], q.rt[k]
            area = abs((r1[0] - r0[0]) * (r2[1] - r0[1]) - (r2[0] - r0[0]) * (r1[1] - r0[1])) * 0.5
            total_area += area
            tri_records.append((q.slot, (r0, r1, r2)))
    assert abs(total_area - 800.0 * 400.0) < 1e-4

    # No two triangles of different layers overlap at any triangle centroid.
    for idx_a, (slot_a, (a0, a1, a2)) in enumerate(tri_records):
        cx, cy = (a0[0] + a1[0] + a2[0]) / 3.0, (a0[1] + a1[1] + a2[1]) / 3.0
        hits = 0
        for idx_b, (_, (b0, b1, b2)) in enumerate(tri_records):
            if idx_b == idx_a:
                continue
            d = (b1[1] - b2[1]) * (b0[0] - b2[0]) + (b2[0] - b1[0]) * (b0[1] - b2[1])
            if abs(d) < 1e-12:
                continue
            l1 = ((b1[1] - b2[1]) * (cx - b2[0]) + (b2[0] - b1[0]) * (cy - b2[1])) / d
            l2 = ((b2[1] - b0[1]) * (cx - b2[0]) + (b0[0] - b2[0]) * (cy - b2[1])) / d
            if min(l1, l2, 1.0 - l1 - l2) > 1e-5:
                hits += 1
        assert hits == 0, f"overlap at centroid ({cx:.2f}, {cy:.2f}) of slot {slot_a}"

    # vertices() emits single-sided triangles and deduplicates identical vertices.
    verts, tris = dd.vertices(plan, Placement(0.0, 0.0), dd.VANILLA_STRIDE)
    raw_v = sum(len(q.corners) for q in plan.quads)
    assert len(verts) < raw_v
    assert len(tris) <= sum(len(q.triangles()) for q in plan.quads)


def test_coplanar_partition_keeps_separate_displays_sharing_uv():
    # Two physically separate screens (0.3 m apart in X, like BEN_CONTINENTALGT_11) reusing
    # the same UV0 region must each stay at their own 3D position and neither may occlude the other.
    t = (100 / 1280, 400 / 1280, 200 / 720, 200 / 720)
    uv = [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0)]
    left = [(-0.4, 0.0, -0.7), (-0.2, 0.0, -0.7), (-0.2, 0.1, -0.7), (-0.4, 0.1, -0.7)]
    right = [(0.1, 0.0, -0.6), (0.3, 0.0, -0.6), (0.3, 0.1, -0.6), (0.1, 0.1, -0.6)]
    tris = [(0, 1, 2), (0, 2, 3)]
    pts = [[left[i] for i in tr] for tr in tris] + [[right[i] for i in tr] for tr in tris]
    uvs = [[uv[i] for i in tr] for tr in tris] * 2
    p = dd.DisplayPatch("interior", 0, t, pts, uvs, (0.0, 0.0, 1.0))
    plan = dd.DigitalPlan(512, 512, bytearray(512 * 512 * 4))
    rows = {(250.0, 270.0): [(150.0, 350.0, 0.5, 0.4)]}
    dd._emit_partitioned_quads(plan, [p], [], [], rows, 20, lambda x, y: (x / 1280.0, y / 720.0))
    rpm_xs = [pt[0] for q in plan.quads if q.slot == dd.RPM for pt in q.corners]
    assert min(rpm_xs) < -0.2 and max(rpm_xs) > 0.1


def test_coplanar_partition_drops_redundant_subsheet_overlay():
    # A partial front strip (+2 mm, like HON_S2000_03's masked glass strips) whose entire UV0
    # sits inside the full base screen behind it must be dropped so its opaque rim cannot
    # parallax-occlude the base screen's live RPM bar.
    t = (100 / 1280, 800 / 1280, 200 / 720, 400 / 720)
    uv_full = [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0)]
    pts_full = [(0.0, 0.0, -0.700), (0.2, 0.0, -0.700), (0.2, 0.1, -0.700), (0.0, 0.1, -0.700)]
    uv_sub = [(0.2, 0.8), (0.8, 0.8), (0.8, 0.2), (0.2, 0.2)]
    pts_sub = [(0.04, 0.02, -0.698), (0.16, 0.02, -0.698), (0.16, 0.08, -0.698), (0.04, 0.08, -0.698)]
    tris = [(0, 1, 2), (0, 2, 3)]
    pts = [[pts_full[i] for i in tr] for tr in tris] + [[pts_sub[i] for i in tr] for tr in tris]
    uvs = [[uv_full[i] for i in tr] for tr in tris] + [[uv_sub[i] for i in tr] for tr in tris]
    p = dd.DisplayPatch("interior", 0, t, pts, uvs, (0.0, 0.0, 1.0))
    plan = dd.DigitalPlan(512, 512, bytearray(512 * 512 * 4))
    rows = {(260.0, 280.0): [(180.0, 820.0, 0.5, 0.4)]}
    dd._emit_partitioned_quads(plan, [p], [], [], rows, 20, lambda x, y: (x / 1280.0, y / 720.0))
    zs = {round(pt[2], 4) for q in plan.quads for pt in q.corners}
    assert zs == {-0.7}


def _make_gear_dash(
    *,
    min_gear: int = -1,
    max_gear: int = 6,
    dur: int = 700,
    pb_exists: bool = True,
    grpm_exists: bool = False,
    behaviour: str = "PROGRESS_BAR",
):
    dash = object.__new__(ds.Dash)
    dash.E = [
        anark.Elem(0, 0, 0, -1, 0, 0, 0, 0, 0, []),
        anark.Elem(1, 0, 0, 0, 1, 7, 0, 0, 0, []),
    ]
    dash.S = ["parent.GAUGE_GEAR"]
    dash.objs = {1: anark.Obj(7, 1, "GAUGE_GEAR", 0, {})}
    dash.nodes = {}
    dash.children = {0: [1]}
    if behaviour == "GEARED_RPM_PROGRESS_BAR":
        dash.slides = {
            1: [{"name": "Master", "dur": 0}]
            + [{"name": s, "dur": 1000} for s in ("R", "N", "1", "2", "3", "4", "5", "6")]
        }
    else:
        dash.slides = {1: [{"name": "Master", "dur": 0}, {"name": "PROGRESS", "dur": dur}]}
    dash.contract = {
        ds.F["METER_GEAR"]: (0xA8, (0).to_bytes(4, "big")),
        ds.F["CONTROL_GEARED_RPM_PROGRESS_BAR"]: (0xA8, (0).to_bytes(4, "big")),
        ds.F["LONG_MIN_GEAR"]: (0x08, min_gear.to_bytes(4, "big", signed=True)),
        ds.F["LONG_MAX_GEAR"]: (0x08, max_gear.to_bytes(4, "big", signed=True)),
        ds.F["BOOLEAN_PROGRESS_BAR_GEAR_EXISTS"]: (0x20, int(pb_exists).to_bytes(4, "big")),
        ds.F["BOOLEAN_ANALOG_GEARED_RPM_TACH_EXISTS"]: (0x20, int(grpm_exists).to_bytes(4, "big")),
        ds.F["TACH_MAX"]: (0x08, (8000).to_bytes(4, "big")),
    }
    dash.behaviours = {1: behaviour}
    dash.comp_state = {1: (1, 0.0)}
    dash.text_override = {}
    dash.log = []
    return dash


def test_meter_gear_min_max_range_and_rounding():
    # Confirmed-static FH1 0x826ade64..0x826adf28 / 0x82807be0 / 0x82e74c20
    # and FM4 0x82368d78..0x82368e30 / 0x822a6d80 / 0x82383420.
    dash = _make_gear_dash(min_gear=-1, max_gear=6, dur=700)
    for g, expected_ms in [("R", 0.0), ("N", 100.0), ("1", 200.0), ("3", 400.0), ("6", 700.0), ("7", 700.0)]:
        dash.apply_state(gear=g)
        assert dash.comp_state[1] == (1, expected_ms), (g, dash.comp_state[1])

    # Automatic R/N/D indicator (min=-1, max=1, dur=200): forward gears clamp to 1 -> 200 ms.
    rnd = _make_gear_dash(min_gear=-1, max_gear=1, dur=200)
    for g, expected_ms in [("R", 0.0), ("N", 100.0), ("1", 200.0), ("4", 200.0)]:
        rnd.apply_state(gear=g)
        assert rnd.comp_state[1] == (1, expected_ms)

    # 1..6 rollover (min=1, max=6, dur=500): R and N clamp to 1 -> 0 ms.
    fwd = _make_gear_dash(min_gear=1, max_gear=6, dur=500)
    for g, expected_ms in [("R", 0.0), ("N", 0.0), ("1", 0.0), ("3", 200.0), ("6", 500.0)]:
        fwd.apply_state(gear=g)
        assert fwd.comp_state[1] == (1, expected_ms)

    # Non-multiple duration rounds half-up via int(dur * frac + 0.5) (SetProgress).
    bmw = _make_gear_dash(min_gear=-1, max_gear=6, dur=639)
    bmw.apply_state(gear="3")
    assert bmw.comp_state[1] == (1, 365.0)

    # Reventon GEARED_RPM_PROGRESS_BAR: BOOLEAN_PROGRESS_BAR_GEAR_EXISTS=False,
    # BOOLEAN_ANALOG_GEARED_RPM_TACH_EXISTS=True selects slide R/N/1..6 and scrubs RPM.
    rev = _make_gear_dash(pb_exists=False, grpm_exists=True, behaviour="GEARED_RPM_PROGRESS_BAR")
    rev.apply_state(rpm=4000.0, gear="3")
    assert rev.comp_state[1] == (5, 500.0)  # slides[5] == "3", 4000/8000 = 0.5 -> 500 ms
    rev.apply_state(rpm=2000.0, gear="R")
    assert rev.comp_state[1] == (1, 250.0)


def test_meter_gear_boxes_and_pack_budget():
    mask = np.zeros((100, 300), bool)
    mask[10:30, 20:50] = True
    mask[10:30, 200:230] = True
    boxes = dd._meter_gear_boxes(mask)
    assert boxes == [(20, 50, 10, 30), (200, 230, 10, 30)]

    # Wide region at 512x512 must shrink to fit without starving MIN_ARTWORK.
    wide_cells = [np.full((40, 400, 3), i * 30, np.uint8) for i in range(7)]
    mg_cols, x_left = dd._pack_meter_gear([((0, 400, 0, 40), wide_cells)], 400, 512)
    assert len(mg_cols) == 1
    assert x_left >= dd.MIN_ARTWORK
    cx, cw, th, _, _ = mg_cols[0]
    assert (
        cx == x_left and cw <= (400 - dd.MIN_ARTWORK) // 2 + 4 and th <= int(dd.GEAR_PITCH * 512) - 2 * dd.CELL_MARGIN
    )


class _FakeMeterGearDash:
    def __init__(self):
        self.behaviours = {1: "PROGRESS_BAR"}
        self.E = [
            anark.Elem(0, 0, 0, -1, 0, 0, 0, 0, 0, []),
            anark.Elem(1, 0, 0, 0, 1, 7, 0, 0, 0, []),
            anark.Elem(2, 0, 0, 1, 2, 1, 0, 0, 0, []),
        ]
        self.children = {0: [1], 1: [2]}
        self.slides = {1: [{"name": "Master", "dur": 0}, {"name": "PROGRESS", "dur": 700}]}
        self.fbf = {"objects": []}
        self.text_override: dict = {}
        self.quad_cache = None
        self.gear = 1

    def field(self, _key):
        return None

    def flag(self, key, *, default=False):
        return True if key == "BOOLEAN_PROGRESS_BAR_GEAR_EXISTS" else default

    def gear_range(self):
        return (-1, 6)

    def number(self, key):
        return 9000.0 if key == "TACH_MAX" else 0.0

    def bound(self, key):
        return 1 if key == "METER_GEAR" else None

    def text(self, _key, _value):
        pass

    def apply_state(self, _mph=0.0, _rpm=0.0, gear="N", **_kw):
        g = ds.parse_gear(gear)
        self.gear = 1 if g is None else max(-1, min(6, g))

    def _apply_gear(self, gear, _rpm, _tmax):
        g = ds.parse_gear(gear)
        self.gear = 1 if g is None else max(-1, min(6, g))

    def drawables(self):
        return []


def test_meter_gear_live_strip_roundtrip():
    # End-to-end build_plan + preview check on a synthetic PROGRESS_BAR gear gauge:
    # each of the 7 DSF gear values (0=R, 1..6) must display its own authored colour.
    from unittest import mock

    from PIL import Image

    colours = {
        -1: (255, 40, 40),
        1: (40, 255, 40),
        2: (40, 120, 255),
        3: (255, 255, 40),
        4: (255, 40, 255),
        5: (40, 255, 255),
        6: (255, 140, 40),
    }

    def fake_render(dash, width=1280, keep=None, _only=None, *, alpha=False, _ss=2, view=None):
        vx0, vx1, vy0, vy1 = view or (0, dd.RT_W, 0, dd.RT_H)
        sc = width / dd.RT_W
        w, h = int(round((vx1 - vx0) * sc)), int(round((vy1 - vy0) * sc))
        arr = np.zeros((h, w, 4 if alpha else 3), np.uint8)
        if not alpha:
            arr[..., :3] = (20, 20, 20)
        if keep is None or keep(2):
            gx0, gx1 = max(0, int(round((140 - vx0) * sc))), min(w, int(round((190 - vx0) * sc)))
            gy0, gy1 = max(0, int(round((130 - vy0) * sc))), min(h, int(round((180 - vy0) * sc)))
            if gx1 > gx0 and gy1 > gy0:
                arr[gy0:gy1, gx0:gx1, :3] = colours[dash.gear]
                if alpha:
                    arr[gy0:gy1, gx0:gx1, 3] = 255
        return Image.fromarray(arr, "RGBA" if alpha else "RGB")

    def fake_iter_diffs(_dash, _frames, _width=1280, view=None):
        vx0, vx1, vy0, vy1 = view or (0, dd.RT_W, 0, dd.RT_H)
        yield 0, np.full((vy1 - vy0, vx1 - vx0, 3), 20, np.uint8)

    t = (100 / 1280, 200 / 1280, 100 / 720, 150 / 720)
    uv = [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0)]
    pts4 = [(0.0, 0.0, -0.7), (0.2, 0.0, -0.7), (0.2, 0.15, -0.7), (0.0, 0.15, -0.7)]
    tris = [(0, 1, 2), (0, 2, 3)]
    patch = dd.DisplayPatch(
        "interior",
        0,
        t,
        [[pts4[i] for i in tr] for tr in tris],
        [[uv[i] for i in tr] for tr in tris],
        (0.0, 0.0, 1.0),
    )

    with mock.patch.object(ds, "render", fake_render), mock.patch.object(ds, "iter_frame_diffs_rgb", fake_iter_diffs):
        plan = dd.build_plan(_FakeMeterGearDash(), [patch], 9000.0, hd_dash=True)
    assert plan is not None
    assert plan.report["gear"] == 1
    assert plan.report["meter_gear"] == 1
    for dsf_gear, forza_gear in [(0, -1), (1, 1), (2, 2), (3, 3), (4, 4), (5, 5), (6, 6)]:
        im = np.asarray(dd.preview(plan, 62, 5400, dsf_gear, 9000, label=False))
        rgb = tuple(int(c) for c in im[55, 65])
        exp = colours[forza_gear]
        assert max(abs(a - b) for a, b in zip(rgb, exp, strict=True)) <= 4, (dsf_gear, rgb, exp)


def _make_undriven_dash(contract_nums: dict[str, tuple[int, float | int]]) -> ds.Dash:
    """Minimal synthetic Dash binding every undriven progress bar and text readout."""
    import struct

    dash = object.__new__(ds.Dash)
    bar_keys = (
        "METER_FUEL",
        "METER_WATER_TEMP",
        "METER_OIL_TEMP",
        "METER_OIL_PRESSURE",
        "METER_BOOST",
        "METER_G_ACCEL_X",
        "METER_G_ACCEL_Y",
    )
    text_keys = (
        "TEXT_FUEL",
        "TEXT_WATER_TEMP",
        "TEXT_OIL_TEMP",
        "TEXT_OIL_PRESSURE",
        "TEXT_EXT_TEMP",
        "TEXT_ODOMETER",
        "TRIP",
        "TEXT_G_ACCEL",
        "TEXT_BOOST",
    )
    dash.E = [anark.Elem(0, 0, 0, -1, 0, 0, 0, 0, 0, [])]
    dash.S = []
    dash.objs = {}
    dash.nodes = {}
    dash.children = {0: []}
    dash.contract = {}
    dash.slides = {}
    dash.comp_state = {}
    dash.behaviours = {}
    dash.text_override = {}
    dash.log = []
    for k in bar_keys:
        idx = len(dash.E)
        s_idx = len(dash.S)
        dash.E.append(anark.Elem(idx, 0, 0, 0, idx, 7, 0, 0, 0, []))
        dash.objs[idx] = anark.Obj(7, idx, k, 0, {})
        dash.children[0].append(idx)
        dash.S.append(f"parent.{k}")
        dash.contract[ds.F[k]] = (0xA8, struct.pack(">I", s_idx))
        dash.slides[idx] = [
            {"name": "Master Slide", "dur": 1000, "entries": []},
            {"name": "PROGRESS", "dur": 1000, "entries": []},
        ]
        dash.comp_state[idx] = (1, 0.0)
        dash.behaviours[idx] = "PROGRESS_BAR"
    for k in text_keys:
        idx = len(dash.E)
        s_idx = len(dash.S)
        dash.E.append(anark.Elem(idx, 0, 0, 0, idx, 4, 0, 0, 0, []))
        dash.objs[idx] = anark.Obj(4, idx, k, 0, {"text": "authored"})
        dash.children[0].append(idx)
        dash.S.append(f"parent.{k}")
        dash.contract[ds.F[k]] = (0xA8, struct.pack(">I", s_idx))
    for k, (kind, val) in contract_nums.items():
        top = (kind << 3) | 0x80
        raw = struct.pack(">i", int(val)) if kind == 1 else struct.pack(">f", float(val))
        dash.contract[ds.F[k]] = (top, raw)
    return dash


def test_undriven_readouts_derived_from_forza_xex():
    # Celsius temp ranges (e.g. Reventon 50..130 C), km speed unit, C external temp,
    # FLOAT_MAX_FUEL = 15.0 (599XX), signed boost range [-1.0, 2.0] (Agera).
    d = _make_undriven_dash(
        {
            "FLOAT_MAX_FUEL": (3, 15.0),
            "WATER_TEMP_MIN": (3, 50.0),
            "WATER_TEMP_MAX": (3, 130.0),
            "OIL_TEMP_MIN": (3, 50.0),
            "OIL_TEMP_MAX": (3, 170.0),
            "FLOAT_MIN_BOOST": (3, -1.0),
            "FLOAT_MAX_BOOST": (3, 2.0),
            "LIST_SPEED_UNIT": (1, 1),
            "LIST_EXTERNAL_TEMP_UNITS": (1, 1),
        }
    )
    d.apply_state()

    def bar_t(key: str) -> float:
        return d.comp_state[d.bound(key)][1]

    # Full tank at spawn (#504); TEXT_FUEL uses FLOAT_MAX_FUEL to 1 decimal.
    assert bar_t("METER_FUEL") == 1000.0
    assert d.text_override[d.bound("TEXT_FUEL")] == "15.0"
    # Water/oil/oil-pressure bars stay at Forza's [0.45, 0.60] midpoint (0.525),
    # ignoring Celsius *_TEMP_MIN/MAX rather than pegging to 100%.
    assert abs(bar_t("METER_WATER_TEMP") - 525.0) < 1e-6
    assert abs(bar_t("METER_OIL_TEMP") - 525.0) < 1e-6
    assert abs(bar_t("METER_OIL_PRESSURE") - 525.0) < 1e-6
    # Neither FM4 nor FH1 binds TEXT_WATER_TEMP / OIL_TEMP / OIL_PRESSURE -> never overwritten.
    assert d.bound("TEXT_WATER_TEMP") not in d.text_override
    assert d.bound("TEXT_OIL_TEMP") not in d.text_override
    assert d.bound("TEXT_OIL_PRESSURE") not in d.text_override
    # G-accel bars centred at 0 g (0.5) and formatted to 2 decimals.
    assert bar_t("METER_G_ACCEL_X") == 500.0
    assert bar_t("METER_G_ACCEL_Y") == 500.0
    assert d.text_override[d.bound("TEXT_G_ACCEL")] == "0.00"
    # Boost 0.0 clamped onto [-1.0, 2.0] -> 1/3; text formatted to 1 decimal.
    assert abs(bar_t("METER_BOOST") - 1000.0 / 3.0) < 1e-4
    assert d.text_override[d.bound("TEXT_BOOST")] == "0.0"
    # External temp: 72 F -> 22.2 C; odometer: 1207008 m -> 001207.0 km; trip -> 000.0.
    assert d.text_override[d.bound("TEXT_EXT_TEMP")] == "22.2"
    assert d.text_override[d.bound("TEXT_ODOMETER")] == "001207.0"
    assert d.text_override[d.bound("TRIP")] == "000.0"

    # Imperial units (LIST_SPEED_UNIT = 0, LIST_EXTERNAL_TEMP_UNITS = 0), positive-only
    # boost range [0.5, 2.0] clamps 0.0 to 0.0, FLOAT_MAX_FUEL = 0 -> "0.0".
    imp = _make_undriven_dash(
        {
            "FLOAT_MAX_FUEL": (3, 0.0),
            "FLOAT_MIN_BOOST": (3, 0.5),
            "FLOAT_MAX_BOOST": (3, 2.0),
            "LIST_SPEED_UNIT": (1, 0),
            "LIST_EXTERNAL_TEMP_UNITS": (1, 0),
        }
    )
    imp.apply_state()
    assert imp.comp_state[imp.bound("METER_BOOST")][1] == 0.0
    assert imp.text_override[imp.bound("TEXT_FUEL")] == "0.0"
    assert imp.text_override[imp.bound("TEXT_EXT_TEMP")] == "72.0"
    assert imp.text_override[imp.bound("TEXT_ODOMETER")] == "000750.0"
    assert imp.text_override[imp.bound("TRIP")] == "000.0"


def test_xenos_edram_transfer_and_fm4_vs_fh1_alpha():
    from dsfforza.convert import lamp_shaders as ls

    # 1. Opaque untinted XDS texel round-trip: sqrt(PWL(u8)) -> E^2 -> linear_to_srgb == PWL_TO_SRGB_LUT.
    pwl_srgb = ds.edram_to_srgb_u8(ds._pwl_sqrt_lut())
    np.testing.assert_allclose(pwl_srgb, ls.PWL_TO_SRGB_LUT, atol=1)

    # 2. Opaque material/text sRGB colour round-trip: sqrt(srgb_to_linear(u)) -> E^2 -> linear_to_srgb == u.
    u = np.arange(256, dtype=np.uint8)
    np.testing.assert_array_equal(ds.edram_to_srgb_u8(ds.srgb_u8_to_edram(u)), u)

    # 3. Translucent white quad at opacity = 0.30 (LOT_EvoraType124_10 FLASH dim keyframe) over black:
    #    FH1 (0x82185bb8 linear alpha): E = 0.30 -> L = 0.09 -> DSF sRGB 85.
    #    FM4 (0x820db328 squared alpha): a = 0.30^2 = 0.09 -> E = 0.09 -> L = 0.0081 -> DSF sRGB 22.
    m_aa = np.eye(4, dtype=np.float64)
    m_rot = np.eye(4, dtype=np.float64)
    c45 = math.cos(math.pi / 4)
    m_rot[:2, :2] = ((c45, c45), (-c45, c45))
    tex_half = np.full((8, 8, 4), (1.0, 1.0, 1.0, 0.5), dtype=np.float32)
    mesh_sq = {
        "verts": [
            (-50.0, -50.0, 0.0, 0.0, 0.0, 1.0),
            (50.0, -50.0, 0.0, 1.0, 0.0, 1.0),
            (50.0, 50.0, 0.0, 1.0, 1.0, 1.0),
            (-50.0, 50.0, 0.0, 0.0, 1.0, 1.0),
        ],
        "tris": [(0, 1, 2), (0, 2, 3)],
    }

    # FH1: tex_a=0.5, op=0.30 -> E=0.15 -> L=0.0225 -> sRGB 41.
    # FM4: tex_a=0.5, op=0.30 -> a=0.0225 -> L=0.00050625 -> sRGB 2.
    for sq, want_untex, want_tex_half in ((False, 85, 41), (True, 22, 2)):
        cache = ds.QuadCache()
        for mat in (m_aa, m_rot):
            for _ in range(2):  # exercise both uncached and QuadCache hit
                cv = ds.Canvas(320, 1, cache=cache, square_mesh_alpha=sq)
                cv.quad(mat, [1.0, 1.0, 1.0, 1.0], 0.30, None)
                px = np.asarray(cv.image(srgb=True))[90, 160, 0]
                assert abs(int(px) - want_untex) <= 1, (sq, px, want_untex)

                cv_t = ds.Canvas(320, 1, cache=cache, square_mesh_alpha=sq)
                cv_t.quad(mat, [1.0, 1.0, 1.0, 1.0], 0.30, tex_half)
                px_t = np.asarray(cv_t.image(srgb=True))[90, 160, 0]
                assert abs(int(px_t) - want_tex_half) <= 1, (sq, px_t, want_tex_half)

        cv_m = ds.Canvas(320, 1, square_mesh_alpha=sq)
        cv_m.mesh(m_aa, [1.0, 1.0, 1.0, 1.0], 0.30, tex_half, mesh_sq)
        px_m = np.asarray(cv_m.image(srgb=True))[90, 160, 0]
        assert abs(int(px_m) - want_tex_half) <= 1, (sq, px_m, want_tex_half)

    # 4. vfont text (Canvas.triangles) keeps linear alpha even when square_mesh_alpha=True (FM4):
    #    at a_total = 0.30, E = 0.30 -> L = 0.09 -> DSF sRGB 85 (NOT 22).
    tri = np.array([[[140.0, 70.0], [180.0, 70.0], [160.0, 110.0]]], dtype=np.float64)
    uv = np.zeros((1, 3, 2), dtype=np.float32)
    cv_txt = ds.Canvas(320, 1, square_mesh_alpha=True)
    cv_txt.triangles(tri, uv, [1.0, 1.0, 1.0], 0.30, [0])
    assert abs(int(np.asarray(cv_txt.image(srgb=True))[85, 160, 0]) - 85) <= 1


def test_live_track_byte61_square_alpha_dxt5_and_preview():
    import io
    from types import SimpleNamespace

    from PIL import Image

    from dsfforza.convert import dash_tracks as dt

    # Track byte 61 encodes FM4 squared alpha (255) vs FH1/colour-ramp linear alpha (0).
    slide30 = dt.Slide(1000, ((0, 30, 0, 0, 0, 0),))
    t_fh1 = dt.Track(slide30, None, 8000, square_alpha=False)
    t_fm4 = dt.Track(slide30, None, 8000, square_alpha=True)
    assert t_fh1.pack()[61] == 0 and t_fm4.pack()[61] == 255
    assert t_fh1 != t_fm4

    # Colour-ramp tracks never set square_alpha even on FM4.
    red = ((0, 0, 0, 85, 0, 170), (100, 255, 0, -1, 0, -1))
    bgf = {"tracks": [{"elem": 0, "prop": ds.P[f"diffuse.{c}"], "keys": red} for c in "rgb"]}
    slides = [{"name": "PROGRESS", "dur": 100, "entries": [{"tracks": [(1, 0), (1, 1), (1, 2)]}]}]
    dash_fm4 = SimpleNamespace(is_fm4=True, E=[SimpleNamespace(parent=7)], bgf=bgf, slides={1: slides})
    assert dt._colour_tracks(dash_fm4, 1, 8000)[7].square_alpha is False

    # Round-trip byte 61 through real DXT5 encoding and preview() on a 512x512 atlas:
    # 30% white over black -> 85 on FH1 (square_alpha=False) vs 22 on FM4 (square_alpha=True).
    for track, want in ((t_fh1, 85), (t_fm4, 22)):
        plan = dd.DigitalPlan(512, 512, bytearray(512 * 512 * 4))
        layers = dt.Layers()
        layers.add((0, 16, 0, 16), track, np.full((16, 16, 4), 255, np.uint8))
        _, tiles = layers.layout(512, 512, (0, 128, 0, 128))
        digs = []
        layers.encode(plan, tiles, digs)
        blob = dd.dxt5_dds(512, 512, plan.rgba)
        decoded = np.asarray(Image.open(io.BytesIO(blob))).copy()
        plan_bc3 = dd.DigitalPlan(512, 512, bytearray(decoded.tobytes()), tracks=plan.tracks, layers=plan.layers)
        slot = (-1, 0)
        rt = [(0, 0), (16, 0), (16, 16), (0, 16)]
        q = dd.Quad([(0, 0, 0)] * 4, dd._face_uvs(rt, slot, None, lambda _x, _y: (0.95, 0.95)), slot)
        q.rt = rt
        plan_bc3.quads.append(q)
        im = np.asarray(dd.preview(plan_bc3, 0, 0, 1, 8000, window=(0, 16, 0, 16), label=False))
        assert abs(int(im[8, 8, 0]) - want) <= 2, (track.square_alpha, im[8, 8], want)


def test_semitransparent_texture_without_zero_alpha_still_squares_on_fm4():
    # #1055: textures with 0 < alpha.min() < 1.0 (e.g. HON_CivicSi_12 shift LEDs,
    # POR_26_GT1_98 shadows) have no zero-alpha texels for UV cropping, but are NOT
    # all_opaque (alpha == 1.0) and must still square alpha on FM4 (square_mesh_alpha=True).
    tex = np.full((8, 8, 4), [1.0, 0.5, 0.25, 0.5], dtype=np.float32)
    row_nz, col_nz, no_zero, all_opaque = ds._tex_alpha_info(tex)
    assert row_nz.all() and col_nz.all() and no_zero and not all_opaque

    m = np.eye(4, dtype=np.float64)
    m[0, 0] = 2.0
    m[1, 1] = 2.0

    # Both streamed (_draw_quad_box / _draw_quad_box_accel) and cached (_quad_layer_box) paths
    # must produce alpha = 0.5^2 = 0.25 when square_mesh_alpha=True, and 0.5 when False.
    for use_cache in (False, True):
        cache = ds.QuadCache() if use_cache else None
        cv_fm4 = ds.Canvas(64, ss=1, cache=cache, square_mesh_alpha=True)
        cv_fm4.quad(m, (1.0, 1.0, 1.0, 1.0), 1.0, tex)
        assert abs(float(cv_fm4.alpha.max()) - 0.25) < 1e-5, (use_cache, float(cv_fm4.alpha.max()))
        assert abs(float(cv_fm4.rgb[..., 0].max()) - 0.25) < 1e-5

        cv_fh1 = ds.Canvas(64, ss=1, cache=cache, square_mesh_alpha=False)
        cv_fh1.quad(m, (1.0, 1.0, 1.0, 1.0), 1.0, tex)
        assert abs(float(cv_fh1.alpha.max()) - 0.50) < 1e-5, (use_cache, float(cv_fh1.alpha.max()))

    # Fully opaque texture (alpha == 1.0 everywhere) reports all_opaque=True and stays 1.0.
    opaque_tex = np.full((8, 8, 4), [1.0, 0.5, 0.25, 1.0], dtype=np.float32)
    assert ds._tex_alpha_info(opaque_tex)[3] is True
    cv_op = ds.Canvas(64, ss=1, cache=ds.QuadCache(), square_mesh_alpha=True)
    cv_op.quad(m, (1.0, 1.0, 1.0, 1.0), 1.0, opaque_tex)
    assert abs(float(cv_op.alpha.max()) - 1.0) < 1e-5


def _synthetic_dash(elems, objs, tracks, slides, contract, behaviours, *, is_fm4=True):
    """Build a minimal Dash instance with quad meshes for dash_tracks unit tests."""
    dash = object.__new__(ds.Dash)
    dash.is_fm4 = is_fm4
    dash.E = elems
    dash.S = []
    dash.objs = objs
    dash.nodes = {}
    dash.quad_cache = ds.QuadCache()
    dash.assets = ds.Assets(ds.Path("."), ds.Path("."))
    dash.fbf = {"objects": list(objs.values()), "meshes": {"heads": [{"a": 18}]}}
    dash.bgf = {
        "elems": elems,
        "strings": dash.S,
        "tracks": tracks,
        "slides": [s for sl in slides.values() for s in sl],
    }
    dash.children = {}
    for e in elems:
        if e.parent >= 0:
            dash.children.setdefault(e.parent, []).append(e.index)
    dash.slides = slides
    dash.contract = {}
    for key, path in contract.items():
        if isinstance(path, tuple):
            dash.contract[ds.F[key]] = path
        else:
            s_idx = len(dash.S)
            dash.S.append(path)
            dash.contract[ds.F[key]] = (0xA8, s_idx.to_bytes(4, "big"))
    dash.behaviours = behaviours
    dash.comp_state = {ci: (1 if len(sl) > 1 else 0, 0.0) for ci, sl in slides.items()}
    dash.text_override = {}
    dash.log = []
    dash._build_eval_caches()
    return dash


def _pack_prop(name: str, value: float) -> tuple[int, bytes]:
    import struct

    return (ds.P[name], struct.pack(">f", value))


def test_bgf_slide_action_kind_separation_and_guard():
    import struct

    # Build a minimal slide section with 1 event (2 actions) and 1 slide entry referencing
    # kind=0 (track 0 enabled) and kind=1 (actions 6 and 7, both >= len(tracks)).
    ev_body = struct.pack(">IIII", 1, 1, 0x12345678, 2) + struct.pack(">IIIII", 1, 2, 3, 4, 5) * 2
    slide_name = b"OFF".ljust(16, b"\0")
    entry = (
        struct.pack(">IBII", 1, 1, 0, 3)
        + struct.pack(">BBH", 0, 1, 0)  # kind=0, enabled=1, track 0
        + struct.pack(">BBH", 1, 0, 6)  # kind=1, enabled=0 (0x0100), action 6
        + struct.pack(">BBH", 1, 1, 7)  # kind=1, enabled=1 (0x0101), action 7
    )
    slide = slide_name + struct.pack(">IBIII", 1, 9, 0, 1000, 1) + entry
    blob = struct.pack(">I", len(ev_body)) + ev_body + struct.pack(">II", 0, len(slide)) + slide
    _head, events, slides, end = anark.parse_slides(blob, 0)
    assert end == len(blob) and len(events) == 1
    assert slides[0]["entries"][0]["tracks"] == [(1, 0)]
    assert slides[0]["entries"][0]["actions"] == [(0, 6), (1, 7)]

    # Unexpected slide ref kind raises ValueError rather than silently dropping.
    bad_entry = struct.pack(">IBII", 1, 1, 0, 1) + struct.pack(">BBH", 2, 1, 0)
    bad_slide = slide_name + struct.pack(">IBIII", 1, 9, 0, 1000, 1) + bad_entry
    bad_blob = struct.pack(">III", 0, 0, len(bad_slide)) + bad_slide
    with np.testing.assert_raises(ValueError):
        anark.parse_slides(bad_blob, 0)

    # Direct raw 0x0100/0x0101 tuples in dash_scene._build_slide_index never index tracks OOB.
    elems = [anark.Elem(0, 0, 0, -1, 0, 7, 0), anark.Elem(1, 0, 0, 0, 1, 1, 0)]
    objs = {0: anark.Obj(0, 0, "Scene", 0, {}), 1: anark.Obj(4, 1, "M", 0, {"mesh": 0})}
    slides_raw = {
        0: [
            {
                "name": "Master Slide",
                "comp": 0,
                "mode": 9,
                "start": 0,
                "dur": 100,
                "entries": [{"elem": 1, "active": 1, "props": [], "tracks": [(0x0100, 99), (0x0101, 99)]}],
            }
        ]
    }
    dash = _synthetic_dash(elems, objs, [], slides_raw, {}, {})
    assert dash._slide_elem[0][0][1][0][2] == ()


def test_shift_lights_inactive_on_progress_uses_flash_geometry_and_zero_progress():
    from dsfforza.convert import dash_tracks as dt

    # Model 2 active on PROGRESS+FLASH at x=0; Model 4 inactive on PROGRESS, active on FLASH at x=200.
    elems = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 7, 0),  # METER_SHIFT_LIGHTS
        anark.Elem(2, 0, 0, 1, 2, 1, 0),  # LED1
        anark.Elem(3, 0, 0, 2, 3, 5, 0),  # Mat1
        anark.Elem(4, 0, 0, 1, 4, 1, 0),  # FlashOnly (like SUZ_1_SX4_11 Rectangle_RED2)
        anark.Elem(5, 0, 0, 4, 5, 5, 0),  # Mat2
    ]
    objs = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(0, 1, "SHIFT", 0, {}),
        2: anark.Obj(4, 2, "LED1", 0, {"mesh": 0}),
        3: anark.Obj(5, 3, "Mat1", 0, {"ambient": [1.0, 0.0, 0.0, 1.0]}),
        4: anark.Obj(4, 4, "RED2", 0, {"mesh": 0}),
        5: anark.Obj(5, 5, "Mat2", 0, {"ambient": [1.0, 0.2, 0.0, 1.0]}),
    }
    tracks = [
        {"elem": 2, "prop": ds.P["opacity"], "keys": [(0, 0.0, 0, 0.0, 0, 100.0), (1000, 100.0, 0, -1.0, 0, -1.0)]},
        {"elem": 4, "prop": ds.P["opacity"], "keys": [(0, 0.0, 0, 0.0, 0, 100.0), (200, 100.0, 0, -1.0, 0, -1.0)]},
    ]
    slides = {
        1: [
            {"name": "Master Slide", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 1,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [
                    {"elem": 2, "active": 1, "props": [], "tracks": [(1, 0)]},
                    {"elem": 4, "active": 0, "props": [], "tracks": []},
                ],
            },
            {
                "name": "FLASH",
                "comp": 1,
                "mode": 0,
                "start": 0,
                "dur": 200,
                "entries": [
                    {"elem": 2, "active": 1, "props": [_pack_prop("opacity", 100.0)], "tracks": []},
                    {
                        "elem": 4,
                        "active": 1,
                        "props": [_pack_prop("position.x", 200.0)],
                        "tracks": [(1, 1)],
                    },
                ],
            },
        ]
    }
    dash = _synthetic_dash(elems, objs, tracks, slides, {"METER_SHIFT_LIGHTS": "parent.SHIFT"}, {1: "SHIFT_LIGHTS"})
    view = (0, ds.PRES_W, 0, ds.PRES_H)
    shown = np.ones((ds.PRES_H, ds.PRES_W), bool)
    layers = dt.collect(dash, view, 8000, shown)
    assert "METER_SHIFT_LIGHTS" in layers.meters
    assert len(layers.boxes) == 2
    boxes = sorted(b for b, _ in layers.boxes)
    # LED1 centred at x=640 (590..690), RED2 centred at x=840 (790..890) from FLASH position.x=200.
    assert boxes[0] == (590, 690, 310, 410)
    assert boxes[1] == (790, 890, 310, 410)
    red2_track = layers.tracks[next(ti for b, ti in layers.boxes if b == boxes[1])]
    assert red2_track.opacity(7200, 8000, 0) == 0.0
    assert red2_track.opacity(7201, 8000, 199) > 0.99


def test_synchronized_opacity_and_rgb_ramp_decomposed_and_chord_checked():
    from dsfforza.convert import dash_tracks as dt

    # Synchronized animated opacity + diffuse.r/g/b (WIE_GTMF5_10/11): single-layer _colour_tracks
    # stays rejected, while 2-layer (C0_e, C1_e) decomposition reproduces the FM4 squared-opacity +
    # RGB ramp and static FLASH hold within < 1 EDRAM LSB across all backgrounds B in [0, 1]^3.
    elems = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 7, 0),
        anark.Elem(2, 0, 0, 1, 2, 1, 0),
        anark.Elem(3, 0, 0, 2, 3, 5, 0),
    ]
    objs = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(0, 1, "SHIFT", 0, {}),
        2: anark.Obj(4, 2, "Core", 0, {"mesh": 0}),
        3: anark.Obj(5, 3, "MatCore", 0, {"ambient": [1.0, 1.0, 1.0, 1.0]}),
    }

    def lin(v0, v1):
        d = v1 - v0
        return [(976, v0, 0, v0 + d / 3, 0, v0 + 2 * d / 3), (1000, v1, 0, -1.0, 0, -1.0)]

    tracks = [
        {"elem": 2, "prop": ds.P["opacity"], "keys": lin(20.0, 70.0)},
        {"elem": 3, "prop": ds.P["diffuse.r"], "keys": lin(238.0, 255.0)},
        {"elem": 3, "prop": ds.P["diffuse.g"], "keys": lin(9.0, 228.0)},
        {"elem": 3, "prop": ds.P["diffuse.b"], "keys": lin(30.0, 9.0)},
    ]
    slides = {
        1: [
            {"name": "Master Slide", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 1,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [
                    {"elem": 2, "active": 1, "props": [_pack_prop("opacity", 20.0)], "tracks": [(1, 0)]},
                    {"elem": 3, "active": 1, "props": [], "tracks": [(1, 1), (1, 2), (1, 3)]},
                ],
            },
            {
                "name": "FLASH",
                "comp": 1,
                "mode": 0,
                "start": 0,
                "dur": 500,
                "entries": [
                    {"elem": 2, "active": 1, "props": [_pack_prop("opacity", 70.0)], "tracks": []},
                    {
                        "elem": 3,
                        "active": 1,
                        "props": [
                            _pack_prop("diffuse.r", 255.0),
                            _pack_prop("diffuse.g", 228.0),
                            _pack_prop("diffuse.b", 9.0),
                        ],
                        "tracks": [],
                    },
                ],
            },
        ]
    }
    dash = _synthetic_dash(elems, objs, tracks, slides, {"METER_SHIFT_LIGHTS": "parent.SHIFT"}, {1: "SHIFT_LIGHTS"})
    view = (0, ds.PRES_W, 0, ds.PRES_H)
    shown = np.ones((ds.PRES_H, ds.PRES_W), bool)
    assert dt._colour_tracks(dash, 1, 0) == {}
    layers = dt.collect(dash, view, 8000, shown)
    assert "METER_SHIFT_LIGHTS" in layers.meters
    assert layers.elements == {2}
    assert len(layers.boxes) == 2
    t_a = layers.tracks[layers.boxes[0][1]]
    t_b = layers.tracks[layers.boxes[1][1]]
    assert not t_a.square_alpha and not t_b.square_alpha
    assert t_a.pack()[61] == 0 and t_b.pack()[61] == 0
    assert len(t_a.progress.keys) <= dt.KEYS and len(t_b.progress.keys) <= dt.KEYS
    c0_q = layers.images[0][0, 0, :3].astype(np.float64) / 255.0
    c1_q = layers.images[1][0, 0, :3].astype(np.float64) / 255.0
    raw_a, raw_b = t_a.progress.pack(), t_b.progress.pack()
    for tc in (0.0, 976.0, 982.0, 988.0, 994.0, 1000.0):
        a_t = (ds.track_value(tracks[0]["keys"], tc) / 100.0) ** 2
        ce = np.array([ds.srgb_to_edram(ds.track_value(tracks[j]["keys"], tc) / 255.0) for j in (1, 2, 3)])
        w1 = dt._eval_packed_slide(raw_a, tc)
        w2 = dt._eval_packed_slide(raw_b, tc)
        assert dt._max_two_layer_error(a_t, ce, w1, w2, c0_q, c1_q) < dt.EDRAM_LSB
    # FLASH holds static endpoint (opacity=70 -> a_T=0.49, C1) with w1=0, w2=0.49.
    assert abs(t_a.opacity(7201, 8000, 100) - 0.0) < 1e-4
    assert abs(t_b.opacity(7201, 8000, 100) - 0.49) < 1e-4

    # Non-collinear RGB curve (Red -> Green -> Blue) deviates far off the Red->Blue chord -> rejected!
    curved_tracks = [
        tracks[0],
        {
            "elem": 3,
            "prop": ds.P["diffuse.r"],
            "keys": [(976, 255.0, 0, 170.0, 0, 85.0), (988, 0.0, 0, 0.0, 0, 0.0), (1000, 0.0, 0, -1.0, 0, -1.0)],
        },
        {
            "elem": 3,
            "prop": ds.P["diffuse.g"],
            "keys": [(976, 0.0, 0, 85.0, 0, 170.0), (988, 255.0, 0, 170.0, 0, 85.0), (1000, 0.0, 0, -1.0, 0, -1.0)],
        },
        {
            "elem": 3,
            "prop": ds.P["diffuse.b"],
            "keys": [(976, 0.0, 0, 0.0, 0, 0.0), (988, 0.0, 0, 85.0, 0, 170.0), (1000, 255.0, 0, -1.0, 0, -1.0)],
        },
    ]
    slides_curved = {
        1: [
            slides[1][0],
            slides[1][1],
            {
                **slides[1][2],
                "entries": [
                    slides[1][2]["entries"][0],
                    {
                        "elem": 3,
                        "active": 1,
                        "props": [
                            _pack_prop("diffuse.r", 0.0),
                            _pack_prop("diffuse.g", 0.0),
                            _pack_prop("diffuse.b", 255.0),
                        ],
                        "tracks": [],
                    },
                ],
            },
        ]
    }
    dash_curved = _synthetic_dash(
        elems, objs, curved_tracks, slides_curved, {"METER_SHIFT_LIGHTS": "parent.SHIFT"}, {1: "SHIFT_LIGHTS"}
    )
    layers_curved = dt.collect(dash_curved, view, 8000, shown)
    assert "METER_SHIFT_LIGHTS" not in layers_curved.meters and not layers_curved.boxes


def test_nested_type7_static_accepted_and_looping_flash_rejected():
    from dsfforza.convert import dash_tracks as dt

    # 1. Pure static-child nested comp (CHE_4_CorvetteZR1_11 / POR_26_GT1_98) -> full native METER_TACH.
    elems = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 7, 0),  # METER_TACH
        anark.Elem(2, 0, 0, 1, 2, 1, 0),  # LED
        anark.Elem(3, 0, 0, 2, 3, 5, 0),
        anark.Elem(4, 0, 0, 1, 4, 7, 0),  # StaticNested
        anark.Elem(5, 0, 0, 4, 5, 1, 0),  # StaticModel (opacity 80%)
        anark.Elem(6, 0, 0, 5, 6, 5, 0),
    ]
    objs = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(0, 1, "TACH", 0, {}),
        2: anark.Obj(4, 2, "LED", 0, {"mesh": 0}),
        3: anark.Obj(5, 3, "M1", 0, {"ambient": [0.0, 1.0, 0.0, 1.0]}),
        4: anark.Obj(0, 4, "StaticNested", 0, {}),
        5: anark.Obj(4, 5, "StaticModel", 0, {"mesh": 0}),
        6: anark.Obj(5, 6, "M2", 0, {"ambient": [1.0, 0.0, 0.0, 1.0]}),
    }
    tracks = [
        {"elem": 2, "prop": ds.P["opacity"], "keys": [(500, 0.0, 0, 0.0, 0, 100.0), (510, 100.0, 0, -1.0, 0, -1.0)]},
        {"elem": 4, "prop": ds.P["opacity"], "keys": [(800, 0.0, 0, 0.0, 0, 100.0), (810, 100.0, 0, -1.0, 0, -1.0)]},
    ]
    slides = {
        1: [
            {"name": "Master Slide", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 1,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [
                    {"elem": 2, "active": 1, "props": [], "tracks": [(1, 0)]},
                    {"elem": 4, "active": 1, "props": [_pack_prop("position.x", 200.0)], "tracks": [(1, 1)]},
                ],
            },
        ],
        4: [
            {"name": "Master Slide", "comp": 4, "mode": 9, "start": 0, "dur": 500, "entries": []},
            {
                "name": "Slide1",
                "comp": 4,
                "mode": 0,
                "start": 0,
                "dur": 500,
                "entries": [{"elem": 5, "active": 1, "props": [_pack_prop("opacity", 80.0)], "tracks": []}],
            },
        ],
    }
    dash = _synthetic_dash(elems, objs, tracks, slides, {"METER_TACH": "parent.TACH"}, {1: "PROGRESS_BAR"})
    view = (0, ds.PRES_W, 0, ds.PRES_H)
    shown = np.ones((ds.PRES_H, ds.PRES_W), bool)
    layers = dt.collect(dash, view, 8000, shown)
    assert "METER_TACH" in layers.meters
    assert layers.elements == {2, 5}
    by_box = {box: layers.tracks[ti] for box, ti in layers.boxes}
    static_tr = by_box[(790, 890, 310, 410)]
    assert static_tr.tach_max == 8000 and abs(static_tr.opacity(7000, 8000, 0) - 0.8) < 1e-6

    # 2. Looping mode=0 nested flash shutter (with active inner track) is rejected rather than
    #    hijacking SHIFT_LIGHTS' 0.9 * redline threshold; sibling non-flashing LED still extracts.
    elems_fl = [
        *elems,
        anark.Elem(7, 0, 0, 1, 7, 7, 0),  # LoopingFlash
        anark.Elem(8, 0, 0, 7, 8, 1, 0),  # ShutterModel
        anark.Elem(9, 0, 0, 8, 9, 5, 0),
    ]
    objs_fl = {
        **objs,
        7: anark.Obj(0, 7, "LoopingFlash", 0, {}),
        8: anark.Obj(4, 8, "Shutter", 0, {"mesh": 0}),
        9: anark.Obj(5, 9, "M3", 0, {"ambient": [0.0, 0.0, 0.0, 1.0]}),
    }
    tracks_fl = [
        *tracks,
        {"elem": 7, "prop": ds.P["opacity"], "keys": [(900, 0.0, 0, 0.0, 0, 100.0), (910, 100.0, 0, -1.0, 0, -1.0)]},
        {
            "elem": 8,
            "prop": ds.P["opacity"],
            "keys": [(0, 0.0, 0, 33.3, 0, 66.7), (125, 100.0, 0, 66.7, 0, 33.3), (250, 0.0, 0, -1.0, 0, -1.0)],
        },
    ]
    slides_fl = {
        1: [
            slides[1][0],
            {
                **slides[1][1],
                "entries": [*slides[1][1]["entries"], {"elem": 7, "active": 1, "props": [], "tracks": [(1, 2)]}],
            },
        ],
        4: slides[4],
        7: [
            {"name": "Master Slide", "comp": 7, "mode": 9, "start": 0, "dur": 500, "entries": []},
            {
                "name": "Slide1",
                "comp": 7,
                "mode": 0,
                "start": 0,
                "dur": 250,
                "entries": [{"elem": 8, "active": 1, "props": [], "tracks": [(1, 3)]}],
            },
        ],
    }
    dash_fl = _synthetic_dash(
        elems_fl, objs_fl, tracks_fl, slides_fl, {"METER_TACH": "parent.TACH"}, {1: "PROGRESS_BAR"}
    )
    assert (
        dt._expand_nested_comp(
            dash_fl, 7, dt.Slide(1000, tuple(tracks_fl[2]["keys"])), tach_max=8000, square_alpha=True
        )
        is None
    )
    _, _, _, _, full_fl, unsup_fl, _ = dt._extract_opacity_meter(dash_fl, "METER_TACH", 8000)
    assert not full_fl and unsup_fl
    layers_fl = dt.collect(dash_fl, view, 8000, shown)
    assert 8 not in layers_fl.elements
    assert layers_fl.elements == {2, 5}
    assert not layers_fl.wipes
    assert all(tr.tach_max == 8000 for tr in layers_fl.tracks)


def test_channels_does_not_skip_empty_or_doubly_nested_type7():
    from dsfforza.convert import dash_tracks as dt

    # An empty type-7 subtree or a doubly-nested type-7 subtree must never be vacuously skipped.
    rgb_keys = [(0, 0.0, 0, 85.0, 0, 170.0), (100, 255.0, 0, -1.0, 0, -1.0)]
    op_keys = [(0, 0.0, 0, 0.0, 0, 100.0), (100, 100.0, 0, -1.0, 0, -1.0)]
    for extra_child in (None, anark.Elem(5, 0, 0, 4, 5, 7, 0)):
        elems = [
            anark.Elem(0, 0, 0, -1, 0, 7, 0),
            anark.Elem(1, 0, 0, 0, 1, 7, 0),
            anark.Elem(2, 0, 0, 1, 2, 1, 0),
            anark.Elem(3, 0, 0, 2, 3, 5, 0),
            anark.Elem(4, 0, 0, 1, 4, 7, 0),  # empty or doubly nested type 7
        ]
        objs = {
            0: anark.Obj(0, 0, "Scene", 0, {}),
            1: anark.Obj(0, 1, "TACH", 0, {}),
            2: anark.Obj(4, 2, "Tick", 0, {"mesh": 0}),
            3: anark.Obj(5, 3, "Mat", 0, {"ambient": [0.0, 0.0, 0.0, 1.0]}),
            4: anark.Obj(0, 4, "SubComp", 0, {}),
        }
        if extra_child is not None:
            elems.append(extra_child)
            objs[5] = anark.Obj(0, 5, "InnerComp", 0, {})
        tracks = [
            {"elem": 3, "prop": ds.P["diffuse.r"], "keys": rgb_keys},
            {"elem": 3, "prop": ds.P["diffuse.g"], "keys": rgb_keys},
            {"elem": 3, "prop": ds.P["diffuse.b"], "keys": rgb_keys},
            {"elem": 4, "prop": ds.P["opacity"], "keys": op_keys},
        ]
        slide = {
            "name": "PROGRESS",
            "comp": 1,
            "mode": 9,
            "start": 0,
            "dur": 100,
            "entries": [
                {"elem": 3, "active": 1, "props": [], "tracks": [(1, 0), (1, 1), (1, 2)]},
                {"elem": 4, "active": 1, "props": [], "tracks": [(1, 3)]},
            ],
        }
        dash = _synthetic_dash(elems, objs, tracks, {1: [slide]}, {"METER_TACH": "parent.TACH"}, {1: "PROGRESS_BAR"})
        assert dt._channels(dash, slide, skip_models=set()) == {}


def test_mixed_meter_extracts_disjoint_leds_and_fixpoint_drops_chain_overlap():
    from dsfforza.convert import dash_tracks as dt

    # METER_TACH has:
    # - elem 2: sliding bar at y=-150 (x in -150..+150)
    # - elem 4: opacity candidate A at y=-110 (overlaps sliding bar -> dropped on pass 1)
    # - elem 6: opacity candidate B at y=-30 (disjoint from bar, but overlaps A -> dropped on pass 2!)
    # - elem 8: opacity candidate C at y=+200 (truly disjoint -> extracted!)
    elems = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 7, 0),
        anark.Elem(2, 0, 0, 1, 2, 1, 0),  # SlidingBar
        anark.Elem(3, 0, 0, 2, 3, 5, 0),
        anark.Elem(4, 0, 0, 1, 4, 1, 0),  # CandA (overlaps bar)
        anark.Elem(5, 0, 0, 4, 5, 5, 0),
        anark.Elem(6, 0, 0, 1, 6, 1, 0),  # CandB (overlaps CandA only)
        anark.Elem(7, 0, 0, 6, 7, 5, 0),
        anark.Elem(8, 0, 0, 1, 8, 1, 0),  # CandC (disjoint)
        anark.Elem(9, 0, 0, 8, 9, 5, 0),
    ]
    objs = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(0, 1, "TACH", 0, {}),
        2: anark.Obj(4, 2, "Bar", 0, {"mesh": 0}),
        3: anark.Obj(5, 3, "MB", 0, {"ambient": [1.0, 1.0, 1.0, 1.0]}),
        4: anark.Obj(4, 4, "CandA", 0, {"mesh": 0}),
        5: anark.Obj(5, 5, "MA", 0, {"ambient": [1.0, 0.0, 0.0, 1.0]}),
        6: anark.Obj(4, 6, "CandB", 0, {"mesh": 0}),
        7: anark.Obj(5, 7, "MB2", 0, {"ambient": [1.0, 1.0, 0.0, 1.0]}),
        8: anark.Obj(4, 8, "CandC", 0, {"mesh": 0}),
        9: anark.Obj(5, 9, "MC", 0, {"ambient": [0.0, 1.0, 0.0, 1.0]}),
    }
    tracks = [
        {"elem": 2, "prop": ds.P["position.x"], "keys": [(0, -100.0, 0, -33.3, 0, 33.3), (1000, 100.0, 0, -1, 0, -1)]},
        {"elem": 4, "prop": ds.P["opacity"], "keys": [(400, 0.0, 0, 0.0, 0, 100.0), (450, 100.0, 0, -1, 0, -1)]},
        {"elem": 6, "prop": ds.P["opacity"], "keys": [(600, 0.0, 0, 0.0, 0, 100.0), (650, 100.0, 0, -1, 0, -1)]},
        {"elem": 8, "prop": ds.P["opacity"], "keys": [(800, 0.0, 0, 0.0, 0, 100.0), (850, 100.0, 0, -1, 0, -1)]},
    ]
    slides = {
        1: [
            {"name": "Master Slide", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 1,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [
                    {"elem": 2, "active": 1, "props": [_pack_prop("position.y", -150.0)], "tracks": [(1, 0)]},
                    {"elem": 4, "active": 1, "props": [_pack_prop("position.y", -110.0)], "tracks": [(1, 1)]},
                    {"elem": 6, "active": 1, "props": [_pack_prop("position.y", -30.0)], "tracks": [(1, 2)]},
                    {"elem": 8, "active": 1, "props": [_pack_prop("position.y", 200.0)], "tracks": [(1, 3)]},
                ],
            },
        ]
    }
    dash = _synthetic_dash(elems, objs, tracks, slides, {"METER_TACH": "parent.TACH"}, {1: "PROGRESS_BAR"})
    view = (0, ds.PRES_W, 0, ds.PRES_H)
    shown = np.ones((ds.PRES_H, ds.PRES_W), bool)
    layers = dt.collect(dash, view, 8000, shown)
    assert "METER_TACH" not in layers.meters
    # Both CandA (overlaps bar) and CandB (overlaps dropped CandA) stay on fallback; only CandC extracts.
    assert layers.elements == {8}
    assert len(layers.boxes) == 1 and layers.boxes[0][0] == (590, 690, 110, 210)
    xf = dt._fallback_changed_mask(dash, view, layers.elements, set())
    x0, x1, y0, y1 = layers.boxes[0][0]
    assert not xf[y0:y1, x0:x1].any()


def test_wipe_track_pack_bc3_roundtrip_and_modes():
    from dsfforza.convert import dash_tracks as dt
    from dsfforza.formats import xds

    slide = dt.Slide(1000, ((0, 0.0, 0, 0.0, 0, 100.0), (1000, 100.0, 0, -1.0, 0, -1.0)))
    t_lin = dt.Track(slide, None, 8000, square_alpha=False, wipe=False)
    t_fm4 = dt.Track(slide, None, 8000, square_alpha=True, wipe=False)
    t_wipe = dt.Track(slide, None, 8000, wipe=True)
    assert t_lin.pack()[61] == 0
    assert t_fm4.pack()[61] == 255
    raw = t_wipe.pack()
    assert raw[61] == dt.WIPE_MODE == 128
    assert int.from_bytes(raw[62:64], "little") == 8000

    # Verify BC3 alpha block round-trip on both 512 and 2048 atlases.
    for size in (512, 2048):
        plan = dd.DigitalPlan(size, size, bytearray(size * size * 4))
        alpha = np.frombuffer(plan.rgba, np.uint8).reshape(size, size, 4)[:, :, 3]
        alpha[0:4, 0:256] = np.repeat(np.frombuffer(raw, np.uint8), 2)
        blob = dd.dxt5_dds(size, size, plan.rgba)
        dec = np.frombuffer(xds.decode_rgba(blob[128:], size, size, b"DXT5"), np.uint8).reshape(size, size, 4)
        for byte_i in (61, 62, 63):
            taps = dec[1:3, 2 * byte_i : 2 * byte_i + 2, 3]
            assert (taps == raw[byte_i]).all(), (size, byte_i, taps)


def test_exclude_needles_unlocks_opacity_and_needle_only_meter_tach():
    from dsfforza.convert import dash_tracks as dt

    # LEX_LFA_10 pattern: rotating Pivot (extracted as DSF needle) + static-child nested type-7 overlay.
    elems = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 7, 0),  # METER_TACH
        anark.Elem(2, 0, 0, 1, 2, 1, 0),  # Pivot (needle)
        anark.Elem(3, 0, 0, 2, 3, 5, 0),
        anark.Elem(4, 0, 0, 1, 4, 7, 0),  # Green nested comp
        anark.Elem(5, 0, 0, 4, 5, 1, 0),  # Ring model
        anark.Elem(6, 0, 0, 5, 6, 5, 0),
    ]
    objs = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(0, 1, "TACH", 0, {}),
        2: anark.Obj(4, 2, "Pivot", 0, {"mesh": 0}),
        3: anark.Obj(5, 3, "MN", 0, {"ambient": [1.0, 1.0, 1.0, 1.0]}),
        4: anark.Obj(0, 4, "Green", 0, {}),
        5: anark.Obj(4, 5, "Ring", 0, {"mesh": 0}),
        6: anark.Obj(5, 6, "MR", 0, {"ambient": [0.0, 1.0, 0.0, 1.0]}),
    }
    tracks = [
        {"elem": 2, "prop": ds.P["rotation.z"], "keys": [(0, 0.0, 0, -1.0, 0, -2.0), (1000, -3.0, 0, -1.0, 0, -1.0)]},
        {"elem": 4, "prop": ds.P["opacity"], "keys": [(700, 0.0, 0, 0.0, 0, 100.0), (720, 100.0, 0, -1.0, 0, -1.0)]},
    ]
    slides = {
        1: [
            {"name": "Master Slide", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 1,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [
                    {"elem": 2, "active": 1, "props": [], "tracks": [(1, 0)]},
                    {"elem": 4, "active": 1, "props": [], "tracks": [(1, 1)]},
                ],
            },
        ],
        4: [
            {"name": "Master Slide", "comp": 4, "mode": 9, "start": 0, "dur": 500, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 4,
                "mode": 9,
                "start": 0,
                "dur": 500,
                "entries": [{"elem": 5, "active": 1, "props": [], "tracks": []}],
            },
        ],
    }
    dash = _synthetic_dash(elems, objs, tracks, slides, {"METER_TACH": "parent.TACH"}, {1: "PROGRESS_BAR"})
    view = (0, ds.PRES_W, 0, ds.PRES_H)
    shown = np.ones((ds.PRES_H, ds.PRES_W), bool)
    layers = dt.collect(dash, view, 9000, shown, exclude={2})
    assert "METER_TACH" in layers.meters
    assert layers.elements == {5} and len(layers.boxes) == 1 and not layers.wipes

    # Pure needle-only METER_TACH (LR_RangeRover_12 / DOD_ShelbyOmniGLHS_86 pattern): 0 layers, METER_TACH native.
    slides_only = {
        1: [
            slides[1][0],
            {**slides[1][1], "entries": [{"elem": 2, "active": 1, "props": [], "tracks": [(1, 0)]}]},
        ]
    }
    dash_only = _synthetic_dash(
        elems[:4],
        {k: objs[k] for k in range(4)},
        tracks[:1],
        slides_only,
        {"METER_TACH": "parent.TACH"},
        {1: "PROGRESS_BAR"},
    )
    layers_only = dt.collect(dash_only, view, 8000, shown, exclude={2})
    assert "METER_TACH" in layers_only.meters and not layers_only.boxes


def test_continuous_wipe_scale_bar_bc3_preview_and_guard_disabled():
    from dsfforza.convert import dash_tracks as dt
    from dsfforza.formats import xds

    # Solid green bar growing horizontally from x=440..840 (scale.x 0 -> 4 anchored at pivot.x=-50)
    # over a dark grey background, plus a sibling shift-light LED outside the bar.
    elems = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 1, 0),  # Background quad
        anark.Elem(2, 0, 0, 1, 2, 5, 0),
        anark.Elem(3, 0, 0, 0, 3, 7, 0),  # METER_TACH
        anark.Elem(4, 0, 0, 3, 4, 1, 0),  # Fill bar (100x100 scaled 0..4 in x from left edge)
        anark.Elem(5, 0, 0, 4, 5, 5, 0),
    ]
    objs = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(4, 1, "BG", 0, {"mesh": 0}),
        2: anark.Obj(5, 2, "MBG", 0, {"ambient": [0.1, 0.1, 0.15, 1.0]}),
        3: anark.Obj(0, 3, "TACH", 0, {}),
        4: anark.Obj(4, 4, "Fill", 0, {"mesh": 0}),
        5: anark.Obj(5, 5, "MFill", 0, {"ambient": [0.1, 0.9, 0.2, 1.0]}),
    }
    tracks = [
        {"elem": 4, "prop": ds.P["scale.x"], "keys": [(0, 0.0, 0, 4.0 / 3, 0, 8.0 / 3), (1000, 4.0, 0, -1.0, 0, -1.0)]},
    ]
    slides = {
        3: [
            {"name": "Master Slide", "comp": 3, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 3,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [
                    {
                        "elem": 4,
                        "active": 1,
                        "props": [
                            _pack_prop("position.x", -200.0),
                            _pack_prop("pivot.x", -50.0),
                            _pack_prop("scale.y", 0.5),
                        ],
                        "tracks": [(1, 0)],
                    }
                ],
            },
        ]
    }
    dash = _synthetic_dash(
        elems,
        objs,
        tracks,
        slides,
        {"METER_TACH": "parent.TACH", "TACH_MAX": 8000.0},
        {3: "PROGRESS_BAR"},
    )
    # Give BG a 600x200 footprint so it covers the display patch.
    dash._base_props[1]["scale.x"] = 6.0
    dash._base_props[1]["scale.y"] = 2.0
    patch = _patch()  # RT window 100..900 x 200..600

    for hd in (False, True):
        plan = dd.build_plan(dash, [patch], 8000.0, hd_dash=hd)
        assert plan is not None
        assert "METER_TACH" in plan.report["live_meters"]
        assert "bar_pieces" not in plan.report
        assert "bar_layer_overlaps" not in plan.report
        assert len(plan.tracks) == 1 and plan.tracks[0].wipe is True
        # Wipe layers must never set guard flag byte 60 (even in 2K).
        alpha = np.frombuffer(plan.rgba, np.uint8).reshape(plan.height, plan.width, 4)[:, :, 3]
        assert alpha[1, 2 * 60] == 0
        assert alpha[1, 2 * 61] == dt.WIPE_MODE

        # Round-trip through actual DXT5 BC3 compression and verify preview at 0 / 4000 / 8000 RPM.
        blob = dd.dxt5_dds(plan.width, plan.height, plan.rgba)
        dec_plan = dd.DigitalPlan(
            plan.width,
            plan.height,
            bytearray(xds.decode_rgba(blob[128:], plan.width, plan.height, b"DXT5")),
            quads=plan.quads,
            tracks=plan.tracks,
            layers=plan.layers,
            filter_cells=plan.filter_cells,
        )
        # Bar spans x=440..840, y=335..385 in RT coords (centre y=360).
        im0 = np.asarray(dd.preview(dec_plan, 0, 0, 1, 8000, window=(400, 880, 320, 400), label=False))
        im50 = np.asarray(dd.preview(dec_plan, 0, 4000, 1, 8000, window=(400, 880, 320, 400), label=False))
        im100 = np.asarray(dd.preview(dec_plan, 0, 8000, 1, 8000, window=(400, 880, 320, 400), label=False))
        # Left quarter (x=540 -> local x=140, y=40): off at 0, bright green at 4000 & 8000.
        assert im0[40, 140, 1] < 45
        assert im50[40, 140, 1] > 180
        assert im100[40, 140, 1] > 180
        # Right quarter (x=740 -> local x=340, y=40): off at 0 & 4000, bright green at 8000.
        assert im0[40, 340, 1] < 45
        assert im50[40, 340, 1] < 45
        assert im100[40, 340, 1] > 180
        # Static background above bar (local y=5, x=140): unchanged across all RPMs.
        assert np.allclose(im0[5, 140], im100[5, 140], atol=4)


def test_non_monotonic_passing_bar_rejected_by_wipe_extractor():
    from dsfforza.convert import dash_tracks as dt

    # A 40px block translating 200px horizontally returns every passed pixel back to base -> rejected.
    elems = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 7, 0),
        anark.Elem(2, 0, 0, 1, 2, 1, 0),
        anark.Elem(3, 0, 0, 2, 3, 5, 0),
    ]
    objs = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(0, 1, "TACH", 0, {}),
        2: anark.Obj(4, 2, "Cursor", 0, {"mesh": 0}),
        3: anark.Obj(5, 3, "MC", 0, {"ambient": [1.0, 0.2, 0.0, 1.0]}),
    }
    tracks = [
        {
            "elem": 2,
            "prop": ds.P["position.x"],
            "keys": [(0, -100.0, 0, -33.3, 0, 33.3), (1000, 100.0, 0, -1.0, 0, -1.0)],
        },
    ]
    slides = {
        1: [
            {"name": "Master Slide", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 1,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [{"elem": 2, "active": 1, "props": [_pack_prop("scale.x", 0.4)], "tracks": [(1, 0)]}],
            },
        ]
    }
    dash = _synthetic_dash(elems, objs, tracks, slides, {"METER_TACH": "parent.TACH"}, {1: "PROGRESS_BAR"})
    view = (0, ds.PRES_W, 0, ds.PRES_H)
    shown = np.ones((ds.PRES_H, ds.PRES_W), bool)
    layers = dt.collect(dash, view, 8000, shown)
    assert "METER_TACH" not in layers.meters and not layers.wipes


def test_wipe_tile_protects_enclosed_digit_and_sibling_layer_rects():
    from dsfforza.convert import dash_tracks as dt

    # 80x80 wipe bbox containing a U-shaped changed bar around a central 20x20 protected digit rect.
    full = np.full((80, 80, 3), 200, np.uint8)
    changed = np.zeros((80, 80), bool)
    changed[4:16, 4:76] = True  # top bar
    changed[64:76, 4:76] = True  # bottom bar
    t_act = np.broadcast_to(np.linspace(0.05, 0.95, 80, dtype=np.float32)[None, :], (80, 80)).copy()
    box = (100, 180, 200, 280)
    tile_rect = (1, 81, 1, 81)
    digit_rect = (130.0, 150.0, 230.0, 250.0)  # local (30..50, 30..50)
    padded = dt._filtered_wipe_tile(full, t_act, changed, box, tile_rect, [digit_rect])
    # Protected digit rect must have alpha == 255 (never-lit), while top/bottom bars have 1..253.
    assert (padded[31:51, 31:51, 3] == 255).all()
    assert (padded[5:17, 5:77, 3] >= 1).all() and (padded[5:17, 5:77, 3] <= dt.WIPE_LEVELS).all()
    assert (padded[65:77, 5:77, 3] >= 1).all() and (padded[65:77, 5:77, 3] <= dt.WIPE_LEVELS).all()


def test_wipe_rejects_uniform_gradual_fade():
    from dsfforza.convert import dash_tracks as dt

    # A uniform gradual fade (0 -> 255 linearly over 16 frames) passes continuous monotonic
    # projection (mono == alpha) but fails actual quantized shader step validation.
    h, w = 8, 8
    base = np.zeros((h, w, 3), np.uint8)
    full = np.full((h, w, 3), 255, np.uint8)
    shown = np.ones((h, w), bool)
    n = dt.WIPE_COARSE_STEPS
    crops = [((0, w, 0, h), np.full((h, w, 3), round(255 * k / n), np.uint8)) for k in range(1, n + 1)]
    coarse = dt._coarse_wipe_bins(crops, base, full, shown)
    assert coarse is not None
    box_rel, ch_crop, _, _, _, _, ever = coarse
    t_act = np.full((h, w), 0.5, np.float32)
    assert not dt._validate_wipe_thresholds(crops, base, full, box_rel, ch_crop, t_act, ever)


def test_wipe_rejects_single_frame_pulse_among_32_pixels():
    from dsfforza.convert import dash_tracks as dt

    # 31 crisp step-wiping pixels + 1 returning pixel pulsing to 255 on a single frame:
    # global 16-frame mean (255 / (32 * 16) = 0.498) is < EDRAM_LSB, yet per-frame off-edge
    # validation (mean 7.97 and max 255 > EDRAM_LSB) must reject it.
    h, w = 4, 8  # 32 pixels
    base = np.zeros((h, w, 3), np.uint8)
    full = np.zeros((h, w, 3), np.uint8)
    full[:, :7] = 255
    full[:3, 7] = 255  # 31 pixels change to 255; pixel (3, 7) returns to 0
    shown = np.ones((h, w), bool)
    n = dt.WIPE_COARSE_STEPS
    crops = []
    for k in range(1, n + 1):
        img = full.copy() if k >= 8 else base.copy()
        if k == 4:
            img[3, 7] = 255  # 1-frame 255-level transient pulse on returning pixel
        crops.append(((0, w, 0, h), img))
    coarse = dt._coarse_wipe_bins(crops, base, full, shown)
    assert coarse is not None
    box_rel, ch_crop, _, _, _, bin_idx, ever = coarse
    t_act = np.full(ch_crop.shape, 7.5 / n, np.float32)
    assert not dt._validate_wipe_thresholds(crops, base, full, box_rel, ch_crop, t_act, ever, bin_idx)


def test_wipe_rejects_returning_flash_among_transitioning_pixels():
    from dsfforza.convert import dash_tracks as dt

    # 127 transitioning pixels + 1 returning pixel flashing by 107 levels at frame 8.
    # The true off-edge mean (denominator = off-edge pixel count = 1) is 107.0, not 107/128.
    h, w = 8, 16  # 128 pixels
    base = np.zeros((h, w, 3), np.uint8)
    full = np.full((h, w, 3), 255, np.uint8)
    full[7, 15] = 0  # 1 returning pixel; 127 changing pixels
    shown = np.ones((h, w), bool)
    n = dt.WIPE_COARSE_STEPS
    crops = []
    for k in range(1, n + 1):
        img = full.copy() if k >= 8 else base.copy()
        if k == 8:
            img[7, 15] = 107
        crops.append(((0, w, 0, h), img))
    coarse = dt._coarse_wipe_bins(crops, base, full, shown)
    assert coarse is not None
    box_rel, ch_crop, _, _, _, bin_idx, ever = coarse
    t_act = np.full(ch_crop.shape, 7.5 / n, np.float32)
    assert not dt._validate_wipe_thresholds(crops, base, full, box_rel, ch_crop, t_act, ever, bin_idx)


def test_wipe_rejects_127_level_transient_among_128_pixels():
    from dsfforza.convert import dash_tracks as dt

    # 127 step-wiping pixels (transition at frame 8) + 1 returning pixel flashing by 127 levels
    # at frame 4 (all 128 pixels off-edge at frame 4 -> L1 mean 127/128 = 0.992 < 1.0, yet
    # strict EDRAM_LSB off-edge bound rejects the 127-level non-monotonic transient).
    h, w = 8, 16  # 128 pixels
    base = np.zeros((h, w, 3), np.uint8)
    full = np.full((h, w, 3), 255, np.uint8)
    full[7, 15] = 0
    shown = np.ones((h, w), bool)
    n = dt.WIPE_COARSE_STEPS
    crops = []
    for k in range(1, n + 1):
        img = full.copy() if k >= 8 else base.copy()
        if k == 4:
            img[7, 15] = 127
        crops.append(((0, w, 0, h), img))
    coarse = dt._coarse_wipe_bins(crops, base, full, shown)
    assert coarse is not None
    box_rel, ch_crop, _, _, _, bin_idx, ever = coarse
    t_act = np.full(ch_crop.shape, 7.5 / n, np.float32)
    assert not dt._validate_wipe_thresholds(crops, base, full, box_rel, ch_crop, t_act, ever, bin_idx)


def test_wipe_rejects_changed_pixel_overshoot_and_dip():
    from dsfforza.convert import dash_tracks as dt

    # Two non-monotonic changed-pixel counterexamples among 127 ordinary wiping pixels that
    # previously escaped via the transition-edge exemption:
    # 1) 0 -> 255 -> 64 (overshoots final value at frame 8, max error 191);
    # 2) 128 -> 0 -> 255 (dips backward before revealing at frame 7, max error 128).
    h, w = 8, 16  # 128 pixels
    shown = np.ones((h, w), bool)
    n = dt.WIPE_COARSE_STEPS

    # Case 1: 0 -> 255 -> 64 overshoot on pixel (7, 15)
    base1 = np.zeros((h, w, 3), np.uint8)
    full1 = np.full((h, w, 3), 255, np.uint8)
    full1[7, 15] = 64
    crops1 = []
    for k in range(1, n + 1):
        img = full1.copy() if k >= 8 else base1.copy()
        if k == 8:
            img[7, 15] = 255
        crops1.append(((0, w, 0, h), img))
    assert dt._coarse_wipe_bins(crops1, base1, full1, shown) is None

    # Case 2: 128 -> 0 -> 255 backward dip on pixel (7, 15)
    base2 = np.zeros((h, w, 3), np.uint8)
    base2[7, 15] = 128
    full2 = np.full((h, w, 3), 255, np.uint8)
    crops2 = []
    for k in range(1, n + 1):
        img = full2.copy() if k >= 8 else base2.copy()
        if k == 7:
            img[7, 15] = 0
        crops2.append(((0, w, 0, h), img))
    assert dt._coarse_wipe_bins(crops2, base2, full2, shown) is None


def test_dash_shader_bind_selects_v1_v2_vs_v3_wipe_uid():
    import io

    from dsfforza.convert import dash_shader
    from dsfforza.formats import chnk

    for size, wipe, expected_uid in (
        (dash_shader.SIZE, False, dash_shader.UID),
        (dash_shader.HD_SIZE, False, dash_shader.HD_UID),
        (dash_shader.SIZE, True, dash_shader.WIPE_UID),
        (dash_shader.HD_SIZE, True, dash_shader.WIPE_HD_UID),
    ):
        marh_payload = bytes(16) + dash_shader.VOLT + bytes(16)
        marh = chnk.Entry("MARH", 0, len(marh_payload), 0, 0, 0, payload=marh_payload)
        marc = chnk.Entry("MARC", 0, 0, 0, 0, 0, children=[marh])
        mat = chnk.Entry("MACO", 0, 0, 0, 0, 0, children=[marc])
        dash_shader.bind(io.BytesIO(), mat, size, wipe=wipe)
        assert marh.payload[16:24] == expected_uid


def test_off_patch_shift_lights_and_tach_skip_fallback():
    from dsfforza.convert import dash_tracks as dt

    # 1. Off-patch METER_SHIFT_LIGHTS (full_meter=True, not visible on `shown`) -> marks done, 0 layers.
    elems_sl = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 7, 0),
        anark.Elem(2, 0, 0, 1, 2, 1, 0),
        anark.Elem(3, 0, 0, 2, 3, 5, 0),
    ]
    objs_sl = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(0, 1, "SHIFT", 0, {}),
        2: anark.Obj(4, 2, "LED", 0, {"mesh": 0}),
        3: anark.Obj(5, 3, "M1", 0, {"ambient": [1.0, 0.0, 0.0, 1.0]}),
    }
    tracks_sl = [
        {"elem": 2, "prop": ds.P["opacity"], "keys": [(500, 0.0, 0, 0.0, 0, 100.0), (520, 100.0, 0, -1.0, 0, -1.0)]}
    ]
    slides_sl = {
        1: [
            {"name": "Master Slide", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 1,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [{"elem": 2, "active": 1, "props": [], "tracks": [(1, 0)]}],
            },
            {
                "name": "FLASH",
                "comp": 1,
                "mode": 0,
                "start": 0,
                "dur": 500,
                "entries": [{"elem": 2, "active": 1, "props": [_pack_prop("opacity", 100.0)], "tracks": []}],
            },
        ]
    }
    dash_sl = _synthetic_dash(
        elems_sl, objs_sl, tracks_sl, slides_sl, {"METER_SHIFT_LIGHTS": "parent.SHIFT"}, {1: "SHIFT_LIGHTS"}
    )
    view = (0, ds.PRES_W, 0, ds.PRES_H)
    shown = np.zeros((ds.PRES_H, ds.PRES_W), bool)
    shown[0:100, 0:100] = True  # LED is centred at (640, 360), completely outside `shown`
    layers_sl = dt.collect(dash_sl, view, 8000, shown)
    assert "METER_SHIFT_LIGHTS" in layers_sl.meters and not layers_sl.boxes

    # 2. Off-patch METER_TACH (moving bar outside `shown`, empty `ever`) -> marks done, 0 layers.
    tracks_ta = [
        {
            "elem": 2,
            "prop": ds.P["position.x"],
            "keys": [(0, -100.0, 0, -33.3, 0, 33.3), (1000, 100.0, 0, -1.0, 0, -1.0)],
        }
    ]
    slides_ta = {
        1: [
            {"name": "Master Slide", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 1,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [{"elem": 2, "active": 1, "props": [], "tracks": [(1, 0)]}],
            },
        ]
    }
    dash_ta = _synthetic_dash(
        elems_sl, objs_sl, tracks_ta, slides_ta, {"METER_TACH": "parent.SHIFT"}, {1: "PROGRESS_BAR"}
    )
    layers_ta = dt.collect(dash_ta, view, 8000, shown)
    assert "METER_TACH" in layers_ta.meters and not layers_ta.boxes and not layers_ta.wipes

    # 3. Passing bar that crosses `shown` at mid-RPM (base == full on `shown`, non-empty `ever`) stays unsupported!
    shown_mid = np.zeros((ds.PRES_H, ds.PRES_W), bool)
    shown_mid[340:380, 620:660] = True  # bar passes through centre at frac=0.5, absent at 0 and 1
    tracks_pass = [
        {
            "elem": 2,
            "prop": ds.P["position.x"],
            "keys": [(0, -300.0, 0, -100.0, 0, 100.0), (1000, 300.0, 0, -1.0, 0, -1.0)],
        }
    ]
    dash_pass = _synthetic_dash(
        elems_sl, objs_sl, tracks_pass, slides_ta, {"METER_TACH": "parent.SHIFT"}, {1: "PROGRESS_BAR"}
    )
    layers_pass = dt.collect(dash_pass, view, 8000, shown_mid)
    assert "METER_TACH" not in layers_pass.meters and not layers_pass.wipes


def test_multi_child_turning_group_needle_and_group_opacity_pushdown():
    from dsfforza.convert import dash_tracks as dt

    # VIP_Viper_13 pattern:
    # - [2] Pivot (turning Group): [3] Needle (aspect ~ 10) + [5] Hub (aspect = 1.0, z=-33)
    # - [7] Redline_Icon (Group, opacity 0->100 on PROGRESS, z=-35 in front of Hub): [8] Tach_Redline (static opacity)
    # - [10] RedlineGlow (nested static type-7, opacity 0->100, z=-5 behind Hub): [11] RedlineCircle
    elems = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 7, 0),  # METER_TACH
        anark.Elem(2, 0, 0, 1, 2, 1, 0),  # Pivot (Group)
        anark.Elem(3, 0, 0, 2, 3, 1, 0),  # Needle (Model)
        anark.Elem(4, 0, 0, 3, 4, 5, 0),
        anark.Elem(5, 0, 0, 2, 5, 1, 0),  # Hub (Model)
        anark.Elem(6, 0, 0, 5, 6, 5, 0),
        anark.Elem(7, 0, 0, 1, 7, 1, 0),  # Redline_Icon (Group)
        anark.Elem(8, 0, 0, 7, 8, 1, 0),  # Tach_Redline (Model)
        anark.Elem(9, 0, 0, 8, 9, 5, 0),
        anark.Elem(10, 0, 0, 1, 10, 7, 0),  # RedlineGlow (nested comp)
        anark.Elem(11, 0, 0, 10, 11, 1, 0),  # RedlineCircle (Model)
        anark.Elem(12, 0, 0, 11, 12, 5, 0),
    ]
    objs = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(0, 1, "Gauge_Tach", 0, {}),
        2: anark.Obj(0, 2, "Pivot", 0, {}),
        3: anark.Obj(4, 3, "Needle", 0, {"mesh": 0}),
        4: anark.Obj(5, 4, "MN", 0, {"ambient": [1.0, 0.1, 0.1, 1.0]}),
        5: anark.Obj(4, 5, "Hub", 0, {"mesh": 0}),
        6: anark.Obj(5, 6, "MH", 0, {"ambient": [0.2, 0.2, 0.2, 1.0]}),
        7: anark.Obj(0, 7, "Redline_Icon", 0, {}),
        8: anark.Obj(4, 8, "Tach_Redline", 0, {"mesh": 0}),
        9: anark.Obj(5, 9, "MR", 0, {"ambient": [1.0, 0.0, 0.0, 1.0]}),
        10: anark.Obj(0, 10, "RedlineGlow", 0, {}),
        11: anark.Obj(4, 11, "RedlineCircle", 0, {"mesh": 0}),
        12: anark.Obj(5, 12, "MG", 0, {"ambient": [0.8, 0.0, 0.0, 1.0]}),
    }
    tracks = [
        {"elem": 2, "prop": ds.P["rotation.z"], "keys": [(0, 1.5, 0, 0.5, 0, -0.5), (1000, -1.5, 0, -1.0, 0, -1.0)]},
        {"elem": 7, "prop": ds.P["opacity"], "keys": [(900, 0.0, 0, 33.3, 0, 66.7), (950, 100.0, 0, -1.0, 0, -1.0)]},
        {"elem": 10, "prop": ds.P["opacity"], "keys": [(850, 0.0, 0, 33.3, 0, 66.7), (950, 100.0, 0, -1.0, 0, -1.0)]},
    ]
    slides = {
        1: [
            {"name": "Master Slide", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 1,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [
                    {"elem": 2, "active": 1, "props": [_pack_prop("position.z", -25.0)], "tracks": [(1, 0)]},
                    {
                        "elem": 3,
                        "active": 1,
                        "props": [
                            _pack_prop("scale.x", 0.12),
                            _pack_prop("scale.y", 1.5),
                            _pack_prop("pivot.y", -50.0),
                        ],
                        "tracks": [],
                    },
                    {
                        "elem": 5,
                        "active": 1,
                        "props": [
                            _pack_prop("scale.x", 1.0),
                            _pack_prop("scale.y", 1.0),
                            _pack_prop("position.z", -8.0),
                        ],
                        "tracks": [],
                    },
                    {
                        "elem": 7,
                        "active": 1,
                        "props": [_pack_prop("position.z", -35.0), _pack_prop("opacity", 0.0)],
                        "tracks": [(1, 1)],
                    },
                    {
                        "elem": 8,
                        "active": 1,
                        "props": [_pack_prop("scale.x", 0.6), _pack_prop("scale.y", 0.6)],
                        "tracks": [],
                    },
                    {
                        "elem": 10,
                        "active": 1,
                        "props": [_pack_prop("position.z", -5.0), _pack_prop("opacity", 0.0)],
                        "tracks": [(1, 2)],
                    },
                ],
            },
        ],
        10: [
            {"name": "Master Slide", "comp": 10, "mode": 9, "start": 0, "dur": 500, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 10,
                "mode": 9,
                "start": 0,
                "dur": 500,
                "entries": [
                    {
                        "elem": 11,
                        "active": 1,
                        "props": [_pack_prop("scale.x", 2.0), _pack_prop("scale.y", 2.0)],
                        "tracks": [],
                    }
                ],
            },
        ],
    }
    dash = _synthetic_dash(
        elems, objs, tracks, slides, {"METER_TACH": "parent.Gauge_Tach", "TACH_MAX": 7000.0}, {1: "PROGRESS_BAR"}
    )
    dash.is_fm4 = False
    patch = _patch()  # RT 100..900 x 200..600, centre (640, 360) is inside patch
    view = (100, 900, 200, 600)
    found, removed = dd._needles(dash, view, [patch], 7000.0, 7000.0)
    assert len(found) == 1 and found[0]["family"] == "tach"
    assert 3 in removed and 2 in removed and 5 not in removed  # Needle + Pivot excluded, Hub kept on display!

    shown = dd.coverage([patch], view, view[1] - view[0], view[3] - view[2])
    layers = dt.collect(dash, view, 7000.0, shown, exclude=removed)
    assert "METER_TACH" in layers.meters
    assert layers.elements == {8, 11} and len(layers.boxes) == 2 and not layers.wipes
    # Painter's order: RedlineCircle (200x200 at z=-5) drawn before Tach_Redline (60x60 at z=-35).
    assert layers.boxes[0][0] == (540, 740, 260, 460)
    assert layers.boxes[1][0] == (610, 670, 330, 390)
    # RedlineCircle has Hub folded into its centre foreground, while Tach_Redline sits in front of Hub (pure red).
    assert layers.images[1][30, 30, 0] > 240 and layers.images[1][30, 30, 1] < 5


def test_failed_flatten_groups_sets_has_unsupported_even_with_nested_comp():
    from dsfforza.convert import dash_tracks as dt

    # Group [2] animates PROGRESS AND its child [3] also animates PROGRESS -> _flatten_groups fails.
    # Sibling static nested comp [5] is valid, yet _extract_opacity_meter must still report
    # has_unsupported=True and full_meter=False rather than silently dropping [2]/[3].
    elems = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 7, 0),
        anark.Elem(2, 0, 0, 1, 2, 1, 0),  # BadGroup
        anark.Elem(3, 0, 0, 2, 3, 1, 0),  # ChildModel
        anark.Elem(4, 0, 0, 3, 4, 5, 0),
        anark.Elem(5, 0, 0, 1, 5, 7, 0),  # ValidNested
        anark.Elem(6, 0, 0, 5, 6, 1, 0),
        anark.Elem(7, 0, 0, 6, 7, 5, 0),
    ]
    objs = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(0, 1, "TACH", 0, {}),
        2: anark.Obj(0, 2, "BadGroup", 0, {}),
        3: anark.Obj(4, 3, "Child", 0, {"mesh": 0}),
        4: anark.Obj(5, 4, "M1", 0, {"ambient": [1.0, 0.0, 0.0, 1.0]}),
        5: anark.Obj(0, 5, "ValidNested", 0, {}),
        6: anark.Obj(4, 6, "NestedModel", 0, {"mesh": 0}),
        7: anark.Obj(5, 7, "M2", 0, {"ambient": [0.0, 1.0, 0.0, 1.0]}),
    }
    ramp = [(0, 0.0, 0, 33.3, 0, 66.7), (1000, 100.0, 0, -1.0, 0, -1.0)]
    tracks = [
        {"elem": 2, "prop": ds.P["opacity"], "keys": ramp},
        {"elem": 3, "prop": ds.P["opacity"], "keys": ramp},
        {"elem": 5, "prop": ds.P["opacity"], "keys": ramp},
    ]
    slides = {
        1: [
            {"name": "Master Slide", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 1,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [
                    {"elem": 2, "active": 1, "props": [], "tracks": [(1, 0)]},
                    {"elem": 3, "active": 1, "props": [], "tracks": [(1, 1)]},
                    {"elem": 5, "active": 1, "props": [_pack_prop("position.x", 200.0)], "tracks": [(1, 2)]},
                ],
            },
        ],
        5: [
            {"name": "Master Slide", "comp": 5, "mode": 9, "start": 0, "dur": 500, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 5,
                "mode": 9,
                "start": 0,
                "dur": 500,
                "entries": [{"elem": 6, "active": 1, "props": [], "tracks": []}],
            },
        ],
    }
    dash = _synthetic_dash(elems, objs, tracks, slides, {"METER_TACH": "parent.TACH"}, {1: "PROGRESS_BAR"})
    tracks_out, _, _, _, full_meter, has_unsupported, _ = dt._extract_opacity_meter(dash, "METER_TACH", 8000)
    assert has_unsupported and not full_meter
    assert 3 not in tracks_out and 6 in tracks_out


def test_off_patch_rejects_narrow_960_980ms_passing_bar():
    import struct

    from dsfforza.convert import dash_tracks as dt

    # A passing bar visible on `shown` only between 960..980 ms (dur=1000) escapes all 16
    # coarse samples (15/16 = 937.5 ms, 16/16 = 1000 ms). With TACH_MAX=8000 and redline=7800,
    # step 40/40 hits 975 ms and must remain on fallback rather than being marked off-patch.
    elems = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 7, 0),
        anark.Elem(2, 0, 0, 1, 2, 1, 0),
        anark.Elem(3, 0, 0, 2, 3, 5, 0),
    ]
    objs = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(0, 1, "TACH", 0, {}),
        2: anark.Obj(4, 2, "PulseBar", 0, {"mesh": 0}),
        3: anark.Obj(5, 3, "MB", 0, {"ambient": [1.0, 0.2, 0.0, 1.0]}),
    }
    tracks = [
        {
            "elem": 2,
            "prop": ds.P["position.x"],
            "keys": [
                (0, -1000.0, 0, -1000.0, 0, -1000.0),
                (959, -1000.0, 0, -1000.0, 0, 0.0),
                (960, 0.0, 0, 0.0, 0, 0.0),
                (980, 0.0, 0, 0.0, 0, -1000.0),
                (981, -1000.0, 0, -1000.0, 0, -1000.0),
                (1000, -1000.0, 0, -1.0, 0, -1.0),
            ],
        }
    ]
    slides = {
        1: [
            {"name": "Master Slide", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 1,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [
                    {
                        "elem": 2,
                        "active": 1,
                        "props": [_pack_prop("scale.x", 0.4), _pack_prop("scale.y", 1.0)],
                        "tracks": [(1, 0)],
                    }
                ],
            },
        ]
    }
    dash = _synthetic_dash(
        elems,
        objs,
        tracks,
        slides,
        {"METER_TACH": "parent.TACH", "TACH_MAX": (0x98, struct.pack(">f", 8000.0))},
        {1: "PROGRESS_BAR"},
    )
    patch = _patch()  # RT 100..900 x 200..600; PulseBar at x=0 sits at RT 620..660 x 310..410 (40x100 = 4000 px)
    view = (100, 900, 200, 600)
    shown = dd.coverage([patch], view, 800, 400)
    layers = dt.collect(dash, view, 8000.0, shown)
    assert "METER_TACH" not in layers.meters and not layers.wipes
    plan = dd.build_plan(dash, [patch], 7800.0)
    assert plan is not None
    assert plan.report["tach_max"] == 8000.0
    assert plan.report["rpm_pixels"] == 4000 and plan.report["bar_pieces"] >= 1


def test_dual_opacity_rgb_rejects_narrow_101_103ms_bezier_excursion():
    from dsfforza.convert import dash_tracks as dt

    # Opacity + RGB ramp over 0..1000 ms where green returns to the chord at 101 and 103 ms
    # but bows upward via Bezier handles at 102 ms (> 60 EDRAM LSB off the chord) -> must fail closed.
    elems = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 7, 0),
        anark.Elem(2, 0, 0, 1, 2, 1, 0),
        anark.Elem(3, 0, 0, 2, 3, 5, 0),
    ]
    objs = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(0, 1, "SHIFT", 0, {}),
        2: anark.Obj(4, 2, "Core", 0, {"mesh": 0}),
        3: anark.Obj(5, 3, "MatCore", 0, {"ambient": [1.0, 1.0, 1.0, 1.0]}),
    }

    def lin(v0, v1):
        d = v1 - v0
        return [(0, v0, 0, v0 + d / 3, 0, v0 + 2 * d / 3), (1000, v1, 0, -1.0, 0, -1.0)]

    g101 = 9.0 + (228.0 - 9.0) * (101.0 / 1000.0)
    g103 = 9.0 + (228.0 - 9.0) * (103.0 / 1000.0)
    green_excursion = [
        (0, 9.0, 0, 9.0 + (g101 - 9.0) / 3, 0, 9.0 + 2 * (g101 - 9.0) / 3),
        (101, g101, 0, 255.0, 0, 255.0),
        (103, g103, 0, g103 + (228.0 - g103) / 3, 0, g103 + 2 * (228.0 - g103) / 3),
        (1000, 228.0, 0, -1.0, 0, -1.0),
    ]
    tracks = [
        {"elem": 2, "prop": ds.P["opacity"], "keys": lin(50.0, 70.0)},
        {"elem": 3, "prop": ds.P["diffuse.r"], "keys": lin(238.0, 255.0)},
        {"elem": 3, "prop": ds.P["diffuse.g"], "keys": green_excursion},
        {"elem": 3, "prop": ds.P["diffuse.b"], "keys": lin(30.0, 9.0)},
    ]
    slides = {
        1: [
            {"name": "Master Slide", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 1,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [
                    {"elem": 2, "active": 1, "props": [_pack_prop("opacity", 50.0)], "tracks": [(1, 0)]},
                    {"elem": 3, "active": 1, "props": [], "tracks": [(1, 1), (1, 2), (1, 3)]},
                ],
            },
            {
                "name": "FLASH",
                "comp": 1,
                "mode": 0,
                "start": 0,
                "dur": 500,
                "entries": [
                    {"elem": 2, "active": 1, "props": [_pack_prop("opacity", 70.0)], "tracks": []},
                    {
                        "elem": 3,
                        "active": 1,
                        "props": [
                            _pack_prop("diffuse.r", 255.0),
                            _pack_prop("diffuse.g", 228.0),
                            _pack_prop("diffuse.b", 9.0),
                        ],
                        "tracks": [],
                    },
                ],
            },
        ]
    }
    dash = _synthetic_dash(elems, objs, tracks, slides, {"METER_SHIFT_LIGHTS": "parent.SHIFT"}, {1: "SHIFT_LIGHTS"})
    view = (0, ds.PRES_W, 0, ds.PRES_H)
    shown = np.ones((ds.PRES_H, ds.PRES_W), bool)
    layers = dt.collect(dash, view, 8000, shown)
    assert "METER_SHIFT_LIGHTS" not in layers.meters and not layers.boxes


def test_dual_opacity_rgb_under_animated_or_dimmed_parent_group_rejected():
    from dsfforza.convert import dash_tracks as dt

    # Dual RGB+opacity model inside an animated (50%->50%) or static non-100% (50%) parent group
    # must fail closed instead of dropping the parent's opacity multiplier.
    elems = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 7, 0),
        anark.Elem(2, 0, 0, 1, 2, 1, 0),  # Parent Group
        anark.Elem(3, 0, 0, 2, 3, 1, 0),  # Dual RGB+opacity Model
        anark.Elem(4, 0, 0, 3, 4, 5, 0),
    ]
    objs = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(0, 1, "SHIFT", 0, {}),
        2: anark.Obj(0, 2, "DimGroup", 0, {}),
        3: anark.Obj(4, 3, "Core", 0, {"mesh": 0}),
        4: anark.Obj(5, 4, "MatCore", 0, {"ambient": [1.0, 1.0, 1.0, 1.0]}),
    }

    def lin(v0, v1):
        d = v1 - v0
        return [(976, v0, 0, v0 + d / 3, 0, v0 + 2 * d / 3), (1000, v1, 0, -1.0, 0, -1.0)]

    base_tracks = [
        {"elem": 3, "prop": ds.P["opacity"], "keys": lin(20.0, 70.0)},
        {"elem": 4, "prop": ds.P["diffuse.r"], "keys": lin(238.0, 255.0)},
        {"elem": 4, "prop": ds.P["diffuse.g"], "keys": lin(9.0, 228.0)},
        {"elem": 4, "prop": ds.P["diffuse.b"], "keys": lin(30.0, 9.0)},
        {"elem": 2, "prop": ds.P["opacity"], "keys": [(0, 50.0, 0, 50.0, 0, 50.0), (1000, 50.0, 0, -1.0, 0, -1.0)]},
    ]
    view = (0, ds.PRES_W, 0, ds.PRES_H)
    shown = np.ones((ds.PRES_H, ds.PRES_W), bool)

    for animated_parent in (True, False):
        parent_entry = (
            {"elem": 2, "active": 1, "props": [_pack_prop("opacity", 50.0)], "tracks": [(1, 4)]}
            if animated_parent
            else {"elem": 2, "active": 1, "props": [_pack_prop("opacity", 50.0)], "tracks": []}
        )
        slides = {
            1: [
                {"name": "Master Slide", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": []},
                {
                    "name": "PROGRESS",
                    "comp": 1,
                    "mode": 9,
                    "start": 0,
                    "dur": 1000,
                    "entries": [
                        parent_entry,
                        {"elem": 3, "active": 1, "props": [_pack_prop("opacity", 20.0)], "tracks": [(1, 0)]},
                        {"elem": 4, "active": 1, "props": [], "tracks": [(1, 1), (1, 2), (1, 3)]},
                    ],
                },
                {
                    "name": "FLASH",
                    "comp": 1,
                    "mode": 0,
                    "start": 0,
                    "dur": 500,
                    "entries": [
                        {"elem": 2, "active": 1, "props": [_pack_prop("opacity", 50.0)], "tracks": []},
                        {"elem": 3, "active": 1, "props": [_pack_prop("opacity", 70.0)], "tracks": []},
                        {
                            "elem": 4,
                            "active": 1,
                            "props": [
                                _pack_prop("diffuse.r", 255.0),
                                _pack_prop("diffuse.g", 228.0),
                                _pack_prop("diffuse.b", 9.0),
                            ],
                            "tracks": [],
                        },
                    ],
                },
            ]
        }
        dash = _synthetic_dash(
            elems, objs, base_tracks, slides, {"METER_SHIFT_LIGHTS": "parent.SHIFT"}, {1: "SHIFT_LIGHTS"}
        )
        layers = dt.collect(dash, view, 8000, shown)
        assert "METER_SHIFT_LIGHTS" not in layers.meters and not layers.boxes


def test_dual_opacity_rgb_with_position_track_rejected():
    import struct

    from dsfforza.convert import dash_tracks as dt

    # A dual RGB+opacity METER_TACH model that also animates position.x (0 -> 300) must fail
    # closed instead of decomposing as a stationary dual layer and freezing at x=640.
    elems = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 7, 0),
        anark.Elem(2, 0, 0, 1, 2, 1, 0),
        anark.Elem(3, 0, 0, 2, 3, 5, 0),
    ]
    objs = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(0, 1, "TACH", 0, {}),
        2: anark.Obj(4, 2, "MovingCore", 0, {"mesh": 0}),
        3: anark.Obj(5, 3, "MatCore", 0, {"ambient": [1.0, 1.0, 1.0, 1.0]}),
    }

    def lin(v0, v1):
        d = v1 - v0
        return [(0, v0, 0, v0 + d / 3, 0, v0 + 2 * d / 3), (1000, v1, 0, -1.0, 0, -1.0)]

    tracks = [
        {"elem": 2, "prop": ds.P["opacity"], "keys": lin(20.0, 70.0)},
        {"elem": 3, "prop": ds.P["diffuse.r"], "keys": lin(238.0, 255.0)},
        {"elem": 3, "prop": ds.P["diffuse.g"], "keys": lin(9.0, 228.0)},
        {"elem": 3, "prop": ds.P["diffuse.b"], "keys": lin(30.0, 9.0)},
        {"elem": 2, "prop": ds.P["position.x"], "keys": lin(0.0, 300.0)},
    ]
    slides = {
        1: [
            {"name": "Master Slide", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 1,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [
                    {"elem": 2, "active": 1, "props": [_pack_prop("opacity", 20.0)], "tracks": [(1, 0), (1, 4)]},
                    {"elem": 3, "active": 1, "props": [], "tracks": [(1, 1), (1, 2), (1, 3)]},
                ],
            },
        ]
    }
    dash = _synthetic_dash(
        elems,
        objs,
        tracks,
        slides,
        {"METER_TACH": "parent.TACH", "TACH_MAX": (0x98, struct.pack(">f", 8000.0))},
        {1: "PROGRESS_BAR"},
    )
    patch = _patch()
    view = (100, 900, 200, 600)
    shown = dd.coverage([patch], view, 800, 400)
    layers = dt.collect(dash, view, 8000.0, shown)
    assert "METER_TACH" not in layers.meters and not layers.boxes
    plan = dd.build_plan(dash, [patch], 8000.0)
    assert plan is not None and plan.report["rpm_pixels"] > 0


def test_off_patch_rejects_969_977ms_bezier_dip_passing_bar():
    import struct

    from dsfforza.convert import dash_tracks as dt

    # Bezier (285, 155, 630, 600) over 969..977 ms dips into RT x <= 900 at t=970 ms
    # (u=0.125, 7760 / 8000 = 0.970) while staying off-patch at endpoints and coarse steps.
    # Exact Bezier convex-hull enclosure must reject off-patch classification.
    elems = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 7, 0),
        anark.Elem(2, 0, 0, 1, 2, 1, 0),
        anark.Elem(3, 0, 0, 2, 3, 5, 0),
    ]
    objs = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(0, 1, "TACH", 0, {}),
        2: anark.Obj(4, 2, "DipBar", 0, {"mesh": 0}),
        3: anark.Obj(5, 3, "MB", 0, {"ambient": [1.0, 0.2, 0.0, 1.0]}),
    }
    tracks = [
        {
            "elem": 2,
            "prop": ds.P["position.x"],
            "keys": [
                (0, 600.0, 0, 600.0, 0, 600.0),
                (969, 285.0, 0, 155.0, 0, 630.0),
                (977, 600.0, 0, 600.0, 0, 600.0),
                (1000, 600.0, 0, -1.0, 0, -1.0),
            ],
        }
    ]
    slides = {
        1: [
            {"name": "Master Slide", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 1,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [
                    {
                        "elem": 2,
                        "active": 1,
                        "props": [_pack_prop("scale.x", 0.5), _pack_prop("scale.y", 1.0)],
                        "tracks": [(1, 0)],
                    }
                ],
            },
        ]
    }
    dash = _synthetic_dash(
        elems,
        objs,
        tracks,
        slides,
        {"METER_TACH": "parent.TACH", "TACH_MAX": (0x98, struct.pack(">f", 8000.0))},
        {1: "PROGRESS_BAR"},
    )
    patch = _patch()  # RT 100..900 x 200..600; scene x=260 puts quad left edge at RT x=875 (inside 100..900)
    view = (100, 900, 200, 600)
    shown = dd.coverage([patch], view, 800, 400)
    layers = dt.collect(dash, view, 8000.0, shown)
    assert "METER_TACH" not in layers.meters and not layers.wipes
    plan = dd.build_plan(dash, [patch], 7760.0)
    assert plan is not None and plan.report["rpm_pixels"] > 0


def test_dual_opacity_rgb_rejects_7ms_endpoint_error_over_black():
    from dsfforza.convert import dash_tracks as dt

    # 1000 ms FM4 ramp: linear opacity 48 -> 70%, R=255, B=0, G Bezier (0, 255, 255, 255).
    # Error peaks at ~1.201 EDRAM LSB around t=7 ms over black; dense verification + local
    # bracket refinement must reject it rather than passing on coarse 62.5 ms samples.
    elems = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 7, 0),
        anark.Elem(2, 0, 0, 1, 2, 1, 0),
        anark.Elem(3, 0, 0, 2, 3, 5, 0),
    ]
    objs = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(0, 1, "SHIFT", 0, {}),
        2: anark.Obj(4, 2, "Core", 0, {"mesh": 0}),
        3: anark.Obj(5, 3, "MatCore", 0, {"ambient": [1.0, 0.0, 0.0, 1.0]}),
    }

    def lin(v0, v1):
        d = v1 - v0
        return [(0, v0, 0, v0 + d / 3, 0, v0 + 2 * d / 3), (1000, v1, 0, -1.0, 0, -1.0)]

    tracks = [
        {"elem": 2, "prop": ds.P["opacity"], "keys": lin(48.0, 70.0)},
        {"elem": 3, "prop": ds.P["diffuse.r"], "keys": lin(255.0, 255.0)},
        {"elem": 3, "prop": ds.P["diffuse.g"], "keys": [(0, 0.0, 0, 255.0, 0, 255.0), (1000, 255.0, 0, -1.0, 0, -1.0)]},
        {"elem": 3, "prop": ds.P["diffuse.b"], "keys": lin(0.0, 0.0)},
    ]
    slides = {
        1: [
            {"name": "Master Slide", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 1,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [
                    {"elem": 2, "active": 1, "props": [_pack_prop("opacity", 48.0)], "tracks": [(1, 0)]},
                    {"elem": 3, "active": 1, "props": [], "tracks": [(1, 1), (1, 2), (1, 3)]},
                ],
            },
            {
                "name": "FLASH",
                "comp": 1,
                "mode": 0,
                "start": 0,
                "dur": 500,
                "entries": [
                    {"elem": 2, "active": 1, "props": [_pack_prop("opacity", 70.0)], "tracks": []},
                    {
                        "elem": 3,
                        "active": 1,
                        "props": [
                            _pack_prop("diffuse.r", 255.0),
                            _pack_prop("diffuse.g", 255.0),
                            _pack_prop("diffuse.b", 0.0),
                        ],
                        "tracks": [],
                    },
                ],
            },
        ]
    }
    dash = _synthetic_dash(elems, objs, tracks, slides, {"METER_SHIFT_LIGHTS": "parent.SHIFT"}, {1: "SHIFT_LIGHTS"})
    view = (0, ds.PRES_W, 0, ds.PRES_H)
    shown = np.ones((ds.PRES_H, ds.PRES_W), bool)
    layers = dt.collect(dash, view, 8000, shown)
    assert "METER_SHIFT_LIGHTS" not in layers.meters and not layers.boxes


def test_off_patch_rejects_z_crossing_behind_to_front_of_zero_mask():
    import struct

    from dsfforza.convert import dash_tracks as dt

    # Animated quad crossing Z = +0.0004 (behind Z=0 opaque mask) to Z = -0.0004 (in front)
    # during 970..977 ms must not collide in the occluder cache and must stay on fallback.
    elems = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 1, 0),  # Static opaque mask at Z=0
        anark.Elem(2, 0, 0, 1, 2, 5, 0),
        anark.Elem(3, 0, 0, 0, 3, 7, 0),  # METER_TACH
        anark.Elem(4, 0, 0, 3, 4, 1, 0),  # Z-crossing quad
        anark.Elem(5, 0, 0, 4, 5, 5, 0),
    ]
    objs = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(4, 1, "Mask", 0, {"mesh": 0}),
        2: anark.Obj(5, 2, "MMask", 0, {"ambient": [0.0, 0.0, 0.0, 1.0]}),
        3: anark.Obj(0, 3, "TACH", 0, {}),
        4: anark.Obj(4, 4, "ZQuad", 0, {"mesh": 0}),
        5: anark.Obj(5, 5, "MZ", 0, {"ambient": [1.0, 0.2, 0.0, 1.0]}),
    }
    tracks = [
        {
            "elem": 4,
            "prop": ds.P["position.z"],
            "keys": [
                (0, 0.0004, 0, 0.0004, 0, 0.0004),
                (969, 0.0004, 0, 0.0004, 0, -0.0004),
                (970, -0.0004, 0, -0.0004, 0, -0.0004),
                (977, -0.0004, 0, -0.0004, 0, 0.0004),
                (978, 0.0004, 0, 0.0004, 0, 0.0004),
                (1000, 0.0004, 0, -1.0, 0, -1.0),
            ],
        }
    ]
    slides = {
        3: [
            {"name": "Master Slide", "comp": 3, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 3,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [
                    {
                        "elem": 4,
                        "active": 1,
                        "props": [_pack_prop("scale.x", 0.4), _pack_prop("scale.y", 1.0)],
                        "tracks": [(1, 0)],
                    }
                ],
            },
        ]
    }
    dash = _synthetic_dash(
        elems,
        objs,
        tracks,
        slides,
        {"METER_TACH": "parent.TACH", "TACH_MAX": (0x98, struct.pack(">f", 8000.0))},
        {3: "PROGRESS_BAR"},
    )
    dash._base_props[1]["scale.x"] = 10.0
    dash._base_props[1]["scale.y"] = 6.0
    patch = _patch()
    view = (100, 900, 200, 600)
    shown = dd.coverage([patch], view, 800, 400)
    layers = dt.collect(dash, view, 8000.0, shown)
    assert "METER_TACH" not in layers.meters and not layers.wipes
    plan = dd.build_plan(dash, [patch], 7760.0)
    assert plan is not None and plan.report["rpm_pixels"] == 4000


def test_off_patch_rejects_mesh_origin_z_crossing_with_offset_vertices():
    import struct

    from dsfforza.convert import dash_tracks as dt

    # Non-quad mesh with local vertices at Z = +10 whose origin moves Z = +1 -> -1 during
    # 970..977 ms across a Z = 0 opaque mask: painter-order sorts by transformed origin Z (-1 < 0),
    # not vertex Z (+9 > 0), so _confirm_off_patch must bound origin Z and reject off-patch.
    elems = [
        anark.Elem(0, 0, 0, -1, 0, 7, 0),
        anark.Elem(1, 0, 0, 0, 1, 1, 0),  # Static opaque mask at Z=0
        anark.Elem(2, 0, 0, 1, 2, 5, 0),
        anark.Elem(3, 0, 0, 0, 3, 7, 0),  # METER_TACH
        anark.Elem(4, 0, 0, 3, 4, 1, 0),  # Offset-Z mesh
        anark.Elem(5, 0, 0, 4, 5, 5, 0),
    ]
    objs = {
        0: anark.Obj(0, 0, "Scene", 0, {}),
        1: anark.Obj(4, 1, "Mask", 0, {"mesh": 0}),
        2: anark.Obj(5, 2, "MMask", 0, {"ambient": [0.0, 0.0, 0.0, 1.0]}),
        3: anark.Obj(0, 3, "TACH", 0, {}),
        4: anark.Obj(4, 4, "ZMesh", 0, {"mesh": 1}),
        5: anark.Obj(5, 5, "MZM", 0, {"ambient": [1.0, 0.2, 0.0, 1.0]}),
    }
    tracks = [
        {
            "elem": 4,
            "prop": ds.P["position.z"],
            "keys": [
                (0, 1.0, 0, 1.0, 0, 1.0),
                (969, 1.0, 0, 1.0, 0, -1.0),
                (970, -1.0, 0, -1.0, 0, -1.0),
                (977, -1.0, 0, -1.0, 0, 1.0),
                (978, 1.0, 0, 1.0, 0, 1.0),
                (1000, 1.0, 0, -1.0, 0, -1.0),
            ],
        }
    ]
    slides = {
        3: [
            {"name": "Master Slide", "comp": 3, "mode": 9, "start": 0, "dur": 1000, "entries": []},
            {
                "name": "PROGRESS",
                "comp": 3,
                "mode": 9,
                "start": 0,
                "dur": 1000,
                "entries": [{"elem": 4, "active": 1, "props": [], "tracks": [(1, 0)]}],
            },
        ]
    }
    dash = _synthetic_dash(
        elems,
        objs,
        tracks,
        slides,
        {"METER_TACH": "parent.TACH", "TACH_MAX": (0x98, struct.pack(">f", 8000.0))},
        {3: "PROGRESS_BAR"},
    )
    dash.fbf["meshes"]["heads"].append(
        {
            "a": 0,
            "verts": [
                (-20.0, -50.0, 10.0, 0.0, 0.0, 1.0, 0.0, 0.0),
                (20.0, -50.0, 10.0, 0.0, 0.0, 1.0, 1.0, 0.0),
                (20.0, 50.0, 10.0, 0.0, 0.0, 1.0, 1.0, 1.0),
                (-20.0, 50.0, 10.0, 0.0, 0.0, 1.0, 0.0, 1.0),
            ],
            "tris": [(0, 1, 2), (0, 2, 3)],
        }
    )
    dash._base_props[1]["scale.x"] = 10.0
    dash._base_props[1]["scale.y"] = 6.0
    patch = _patch()
    view = (100, 900, 200, 600)
    shown = dd.coverage([patch], view, 800, 400)
    layers = dt.collect(dash, view, 8000.0, shown)
    assert "METER_TACH" not in layers.meters and not layers.wipes
    plan = dd.build_plan(dash, [patch], 7760.0)
    assert plan is not None and plan.report["rpm_pixels"] == 4000


def test_off_patch_keeps_partially_excluded_pivot_rotation_for_sibling_hub():
    import struct

    from dsfforza.convert import dash_tracks as dt

    # Turning Pivot (rot.z: 0 -> 1.9*pi) with extracted Needle (horizontal 100x8, aspect ~12.5)
    # and unextracted sibling Hub (10x10 square, aspect 1.0, at (+100, -173.2), radius 200).
    # At t=0 both lie inside view=(636, 745, 356, 564) so combined aspect < 4 while Needle >= 4.
    # Hub crosses the 8x8 shown window (648..656, 556..564) strictly between coarse steps
    # k=15/16 (x=602..612) and k=16/16 (x=676..686), landing dead-on at t=975 ms (step 40/40 for
    # redline=7800, TACH_MAX=8000). Both without and with its own track on Hub, _confirm_off_patch
    # must retain Pivot's rotation.z and fail closed so fallback preserves Hub's 64 pixels.
    def _rect_patch(x0, x1, y0, y1):
        pts = [(0.0, 0.0, -0.7), (0.05, 0.0, -0.7), (0.05, 0.05, -0.7), (0.0, 0.05, -0.7)]
        uv = [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0)]
        tris = [(0, 1, 2), (0, 2, 3)]
        t = (x0 / 1280.0, (x1 - x0) / 1280.0, y0 / 720.0, (y1 - y0) / 720.0)
        return dd.DisplayPatch(
            "interior", 0, t, [[pts[i] for i in tr] for tr in tris], [[uv[i] for i in tr] for tr in tris], (0, 0, 1)
        )

    patches = [_rect_patch(636, 745, 356, 364), _rect_patch(648, 656, 556, 564)]
    view = (636, 745, 356, 564)
    shown = dd.coverage(patches, view, view[1] - view[0], view[3] - view[2])

    for hub_has_track in (False, True):
        elems = [
            anark.Elem(0, 0, 0, -1, 0, 7, 0),
            anark.Elem(1, 0, 0, 0, 1, 7, 0),  # METER_TACH
            anark.Elem(2, 0, 0, 1, 2, 1, 0),  # Pivot (Group)
            anark.Elem(3, 0, 0, 2, 3, 1, 0),  # Needle (Model)
            anark.Elem(4, 0, 0, 3, 4, 5, 0),
            anark.Elem(5, 0, 0, 2, 5, 1, 0),  # Hub (Model, unextracted sibling)
            anark.Elem(6, 0, 0, 5, 6, 5, 0),
            anark.Elem(7, 0, 0, 1, 7, 1, 0),  # Off-patch moving dummy (forces wipe path when hub has no track)
            anark.Elem(8, 0, 0, 7, 8, 5, 0),
        ]
        objs = {
            0: anark.Obj(0, 0, "Scene", 0, {}),
            1: anark.Obj(0, 1, "TACH", 0, {}),
            2: anark.Obj(0, 2, "Pivot", 0, {}),
            3: anark.Obj(4, 3, "Needle", 0, {"mesh": 0}),
            4: anark.Obj(5, 4, "MN", 0, {"ambient": [1.0, 1.0, 1.0, 1.0]}),
            5: anark.Obj(4, 5, "Hub", 0, {"mesh": 0}),
            6: anark.Obj(5, 6, "MH", 0, {"ambient": [1.0, 0.2, 0.0, 1.0]}),
            7: anark.Obj(4, 7, "Dummy", 0, {"mesh": 0}),
            8: anark.Obj(5, 8, "MD", 0, {"ambient": [0.0, 1.0, 0.0, 1.0]}),
        }
        sweep = 1.9 * math.pi
        tracks = [
            {
                "elem": 2,
                "prop": ds.P["rotation.z"],
                "keys": [(0, 0.0, 0, sweep / 3, 0, 2 * sweep / 3), (1000, sweep, 0, -1.0, 0, -1.0)],
            },
            {
                "elem": 7,
                "prop": ds.P["position.x"],
                "keys": [(0, -1000.0, 0, -950.0, 0, -900.0), (1000, -850.0, 0, -1.0, 0, -1.0)],
            },
            {
                "elem": 5,
                "prop": ds.P["scale.x"],
                "keys": [(0, 0.1, 0, 0.1, 0, 0.1), (1000, 0.1, 0, -1.0, 0, -1.0)],
            },
        ]
        entries = [
            {"elem": 2, "active": 1, "props": [], "tracks": [(1, 0)]},
            {
                "elem": 3,
                "active": 1,
                "props": [
                    _pack_prop("scale.x", 1.0),
                    _pack_prop("scale.y", 0.08),
                    _pack_prop("pivot.x", -50.0),
                ],
                "tracks": [],
            },
            {
                "elem": 5,
                "active": 1,
                "props": [
                    _pack_prop("position.x", 100.0),
                    _pack_prop("position.y", -173.205),
                    _pack_prop("scale.x", 0.1),
                    _pack_prop("scale.y", 0.1),
                ],
                "tracks": [(1, 2)] if hub_has_track else [],
            },
        ]
        if not hub_has_track:
            entries.append({"elem": 7, "active": 1, "props": [], "tracks": [(1, 1)]})
        slides = {
            1: [
                {"name": "Master Slide", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": []},
                {"name": "PROGRESS", "comp": 1, "mode": 9, "start": 0, "dur": 1000, "entries": entries},
            ]
        }
        dash = _synthetic_dash(
            elems,
            objs,
            tracks,
            slides,
            {"METER_TACH": "parent.TACH", "TACH_MAX": (0x98, struct.pack(">f", 8000.0))},
            {1: "PROGRESS_BAR"},
        )
        found, excl = dd._needles(dash, view, patches, 8000.0, 7800.0)
        assert len(found) == 1 and found[0]["family"] == "tach"
        assert 2 in excl and 3 in excl and 5 not in excl
        layers = dt.collect(dash, view, 8000.0, shown, exclude=excl)
        assert "METER_TACH" not in layers.meters and not layers.wipes
        plan = dd.build_plan(dash, patches, 7800.0)
        assert plan is not None and plan.report["rpm_pixels"] >= 64 and plan.report["bar_pieces"] >= 1
