"""Ray-trimmed windscreen `_Rim` tests for DriverEye cockpit glass (P1 #4A).

uv run python -m tests.test_interior_glass_rim
"""

from __future__ import annotations

import math
from types import SimpleNamespace

import numpy as np
from tests.test_interior_glass import CRACK_UV, SHARD_UV, _host_window, _quad, _side_window

from dsfforza.convert import glass
from dsfforza.convert.cockpit import interior as ci
from dsfforza.formats import carbin


def _rect_tris(x0: float, x1: float, y0: float, y1: float, z: float, *, flip: bool = False) -> list:
    a, b, c, d = (x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)
    return [(a, c, b), (a, d, c)] if flip else [(a, b, c), (a, c, d)]


def _frit_frame(z: float, *, x_out=0.70, x_in=0.58, y_bot_out=0.0, y_bot_in=0.10, y_top_in=0.55, y_top_out=0.70):
    """Opaque perimeter band (top headliner/banner + left/right pillars + bottom cowl) at `z`."""
    return (
        _rect_tris(-x_out, x_out, y_top_in, y_top_out, z)  # top frit / headliner / banner
        + _rect_tris(-x_out, x_out, y_bot_out, y_bot_in, z)  # bottom dash cowl
        + _rect_tris(x_in, x_out, y_bot_in, y_top_in, z)  # left A-pillar
        + _rect_tris(-x_out, -x_in, y_bot_in, y_top_in, z)  # right A-pillar
    )


def _donor_four_edges(z: float = 1.0):
    """1.4 x 0.7 m vanilla-like windscreen donor with shards & cracks 2 cm inside each edge."""
    overlay = [
        # Top-left shard & upper-centre shard
        (((0.66, 0.68, z), (0.64, 0.68, z), (0.66, 0.66, z)), SHARD_UV, (0.6,) * 3),
        (((-0.02, 0.68, z), (0.02, 0.68, z), (0.0, 0.66, z)), SHARD_UV, (0.6,) * 3),
        # Bottom-centre shard
        (((-0.02, 0.02, z), (0.02, 0.02, z), (0.0, 0.04, z)), SHARD_UV, (0.6,) * 3),
        # Right-edge crack
        (((-0.68, 0.35, z), (-0.64, 0.35, z), (-0.64, 0.36, z)), CRACK_UV, (0.5,) * 3),
    ]
    w = _host_window((0, 5), 1.4, 0.7, z, overlay)
    w.car = 227
    return w


def _build_windscreen(host, *, eye_dsf=None, occluders=None, z: float = 1.0):
    g = glass.InteriorGlass(host=host, eye_dsf=eye_dsf, occluders=occluders)
    for pts in _quad(-0.70, 0.70, 0.0, 0.70, z):
        g.add("glassF", pts, [(0.0, 0.0, 1.0)] * 3, [0.5] * 3, b"\x00\x05\x00\x01")
    return g


def test_windscreen_rim_trims_to_visible_daylight_opening_and_keeps_surface_intact():
    """Opaque interior frit/pillars/headliner/cowl 3 mm inward of the windscreen trims
    `_Rim` to the visible daylight opening so cracks & shards land unoccluded from
    `eye_dsf`, while the intact `surface` smear mesh keeps its full outer extent."""
    eye = (0.0, 0.35, 0.0)
    occluders = np.asarray(_frit_frame(z=0.997), dtype=np.float64)
    donor = _donor_four_edges(z=1.0)

    # Baseline (no ray-trimming): every overlay triangle is hidden behind the frit frame.
    g_raw = _build_windscreen([donor])
    raw_tris = g_raw.triangles()
    raw_ov = [c for c, r in raw_tris if r != "surface"]
    assert len(raw_ov) == 4
    raw_cent = np.array([np.mean([v[0] for v in tri], axis=0) for tri in raw_ov])
    raw_blocked = glass._moller_trumbore_blocked(np.asarray(eye), raw_cent - np.asarray(eye), occluders)
    assert raw_blocked.all()

    # Ray-trimmed via direct InteriorGlass kwargs AND via Donors.fresh():
    for g in (
        _build_windscreen([donor], eye_dsf=eye, occluders=occluders),
        _build_windscreen(glass.Donors(windows=[donor]).fresh(eye_dsf=eye, occluders=occluders)),
    ):
        tris = g.triangles()
        surf = [c for c, r in tris if r == "surface"]
        ov = [c for c, r in tris if r != "surface"]
        assert len(ov) == 4
        # Every crack & shard centroid is now strictly unoccluded from eye_dsf!
        cent = np.array([np.mean([v[0] for v in tri], axis=0) for tri in ov])
        blocked = glass._moller_trumbore_blocked(np.asarray(eye), cent - np.asarray(eye), occluders)
        assert not blocked.any(), f"expected 0 occluded shards, got {blocked.sum()}/{len(blocked)}"
        # Upper shards shifted down below the y=0.55 headliner/banner edge
        assert cent[:, 1].max() < 0.55
        # Lower shard shifted up above the y=0.10 dash cowl edge
        assert cent[:, 1].min() > 0.10
        # Intact surface mesh stays full outer windscreen extent (no holes cut in surface)
        surf_pts = [v[0] for tri in surf for v in tri]
        assert min(p[0] for p in surf_pts) <= -0.699 and max(p[0] for p in surf_pts) >= 0.699
        assert min(p[1] for p in surf_pts) <= 0.001 and max(p[1] for p in surf_pts) >= 0.699


def test_inward_1mm_frit_both_windings_trims_while_outward_and_behind_eye_ignore():
    """A 1 mm inward frit (closer than glass despite LIFT=2 mm) trims the rim regardless
    of triangle winding (D3DCULL_NONE), while an exterior panel 1 mm behind the glass or
    a panel behind eye_dsf does not trim `_Rim`."""
    eye = (0.0, 0.35, 0.0)
    donor = _donor_four_edges(z=1.0)
    pane = _build_windscreen([]).panes()["glassf/windscreen"]
    base_rim = glass._Rim(pane)

    # 1 mm inward (z = 0.999 vs glass z = 1.0): trims for both CW and CCW windings
    for flip in (False, True):
        inward_banner = np.asarray(_rect_tris(-0.70, 0.70, 0.50, 0.70, 0.999, flip=flip), dtype=np.float64)
        g = _build_windscreen([donor], eye_dsf=eye, occluders=inward_banner)
        trimmed = g._rim("glassf/windscreen", pane)
        assert trimmed.half[1] < base_rim.half[1] - 0.05

    # 1 mm outward behind glass (z = 1.001) and behind eye (z = -0.2): must NOT trim
    outward_roof = np.asarray(_rect_tris(-0.70, 0.70, 0.50, 0.70, 1.001), dtype=np.float64)
    behind_eye = np.asarray(_rect_tris(-0.70, 0.70, 0.0, 0.70, -0.20), dtype=np.float64)
    for occ in (outward_roof, behind_eye):
        g = _build_windscreen([donor], eye_dsf=eye, occluders=occ)
        rim = g._rim("glassf/windscreen", pane)
        assert rim.centre == base_rim.centre and rim.half == base_rim.half


def test_fail_closed_fallbacks_and_nonfinite_guards():
    """Full occlusion, degenerate visible slits, eye on glass, non-finite eye, and
    non-finite occluders fail closed cleanly without crashing or dropping glass."""
    donor = _donor_four_edges(z=1.0)
    eye = (0.0, 0.35, 0.0)
    pane = _build_windscreen([]).panes()["glassf/windscreen"]
    base_rim = glass._Rim(pane)

    # 1. Completely blocked windscreen (solid visor/wall): falls back to unculled _Rim
    solid_wall = np.asarray(_rect_tris(-1.0, 1.0, -0.5, 1.5, 0.5), dtype=np.float64)
    g_wall = _build_windscreen([donor], eye_dsf=eye, occluders=solid_wall)
    rim_wall = g_wall._rim("glassf/windscreen", pane)
    assert rim_wall.centre == base_rim.centre and rim_wall.half == base_rim.half
    assert len([r for _, r in g_wall.triangles() if r != "surface"]) == 4

    # 2. Tiny visible pinhole (< MIN_WINDOW_AREA = 0.02 m2): falls back to unculled _Rim
    tiny_hole = np.asarray(
        _frit_frame(z=0.5, x_out=1.0, x_in=0.02, y_bot_out=-0.5, y_bot_in=0.33, y_top_in=0.37, y_top_out=1.5),
        dtype=np.float64,
    )
    assert glass._ray_trim_cells(pane, eye, tiny_hole) is None

    # 3. Non-finite eye_dsf, eye on glass, empty occluders
    assert glass._ray_trim_cells(pane, (math.nan, 0.35, 0.0), solid_wall) is None
    assert glass._ray_trim_cells(pane, (0.0, math.inf, 0.0), solid_wall) is None
    assert glass._ray_trim_cells(pane, (0.0, 0.35, 1.0), solid_wall) is None
    assert glass._ray_trim_cells(pane, eye, np.empty((0, 3, 3), dtype=np.float64)) is None

    # 4. Non-finite triangle mixed with valid banner: bad tri ignored, valid banner still trims
    banner = np.asarray(_rect_tris(-0.70, 0.70, 0.50, 0.70, 0.995), dtype=np.float64)
    bad = np.array([[[math.nan, 0.0, 0.5], [0.0, 1.0, 0.5], [1.0, 0.0, 0.5]]], dtype=np.float64)
    mixed = np.concatenate([bad, banner], axis=0)
    coords = glass._ray_trim_cells(pane, eye, mixed)
    assert coords is not None
    trimmed = glass._Rim(pane, coords=coords)
    assert trimmed.half[1] < base_rim.half[1] - 0.05


def test_non_windscreen_slots_are_never_trimmed():
    """Side windows and rear windows ignore `eye_dsf`/`occluders` completely."""
    eye = (0.0, 0.50, 0.0)
    # Wall blocking both side and rear windows from the eye
    side_wall = np.asarray(
        [
            ((0.5, 0.0, -1.0), (0.5, 0.0, 1.0), (0.5, 1.0, 1.0)),
            ((0.5, 0.0, -1.0), (0.5, 1.0, 1.0), (0.5, 1.0, -1.0)),
        ],
        dtype=np.float64,
    )
    rear_wall = np.asarray(_rect_tris(-1.0, 1.0, 0.0, 1.0, -0.5), dtype=np.float64)
    occ = np.concatenate([side_wall, rear_wall], axis=0)

    side_crack = (((0.8, 0.5, 0.2), (0.8, 0.5, 0.25), (0.8, 0.505, 0.25)), CRACK_UV, (0.5,) * 3)
    rear_shard = (((0.4, 0.38, -1.0), (0.38, 0.38, -1.0), (0.4, 0.36, -1.0)), SHARD_UV, (0.5,) * 3)
    front_dummy = _host_window((0, 5), 1.4, 0.7, 1.0, [])
    rear_donor = _host_window((0, 22), 1.0, 0.4, -1.0, [rear_shard])
    side_donor = _side_window((10, 13), 0.8, 0.0, 0.6, [side_crack], car=7)
    front_dummy.car = rear_donor.car = 10

    g_base = glass.InteriorGlass(host=glass.Donors(windows=[front_dummy, rear_donor, side_donor], eye_z=-0.2))
    g_occ = glass.InteriorGlass(
        host=glass.Donors(windows=[front_dummy, rear_donor, side_donor], eye_z=-0.2, eye_dsf=eye, occluders=occ)
    )
    for g in (g_base, g_occ):
        for pts in (
            ((0.8, 0.3, 0.0), (0.8, 0.3, 0.6), (0.8, 0.7, 0.6)),
            ((0.8, 0.3, 0.0), (0.8, 0.7, 0.6), (0.8, 0.7, 0.0)),
        ):
            g.add("glassLF", pts, [(1.0, 0.0, 0.0)] * 3, [0.5] * 3, bytes((10, 13, 0, 1)))
        for pts in _quad(-0.5, 0.5, 0.0, 0.4, -1.0):
            g.add("glassR", pts, [(0.0, 0.0, -1.0)] * 3, [0.5] * 3, bytes((0, 22, 0, 1)))
    assert g_occ.triangles() == g_base.triangles()


def test_tiled_frustum_matches_brute_force_moller_trumbore_including_straddling_tris():
    """Tile-binned frustum culling + straddling-triangle handling produces bit-for-bit
    identical hit masks to brute-force 3D Moller-Trumbore."""
    rng = np.random.default_rng(42)
    eye = np.array([0.35, 0.34, -0.10], dtype=np.float64)
    # 500 windscreen sample points
    xs = rng.uniform(-0.7, 0.7, 500)
    ys = rng.uniform(0.05, 0.65, 500)
    zs = 0.90 - 0.15 * ys + 0.05 * xs * xs
    pts = np.column_stack([xs, ys, zs])
    # Mix of in-front occluders, straddling-eye-plane occluders, and behind-eye triangles
    tris = []
    tris.extend(_frit_frame(z=0.75))
    # Triangle straddling eye plane (one vertex behind eye, two ahead)
    tris.append(((0.35, 0.30, -0.30), (0.20, 0.55, 0.40), (0.50, 0.55, 0.40)))
    # Random clutter
    for _ in range(80):
        c = rng.uniform([-1.0, -0.2, -0.4], [1.0, 1.0, 1.2], size=(3,))
        o = rng.uniform(-0.12, 0.12, size=(3, 3))
        tris.append(tuple(tuple(p) for p in (c[None, :] + o)))
    occ = np.asarray(tris, dtype=np.float64)

    got = glass._ray_blocked_by_occluders(eye, pts, occ)
    ref = glass._moller_trumbore_blocked(eye, pts - eye[None, :], occ)
    assert got is not None
    assert np.array_equal(got, ref)
    # Also verify pure-NumPy tiled fallback (when _accel is unavailable) matches bit-for-bit
    from unittest import mock

    from dsfforza import _accel

    with mock.patch.object(_accel, "load", return_value=None):
        got_py = glass._ray_blocked_by_occluders(eye, pts, occ)
    assert got_py is not None
    assert np.array_equal(got_py, ref)


def test_cockpit_occluder_tris_filters_glass_and_respects_decal_selection():
    """_cockpit_occluder_tris collects opaque interior/shell/banner triangles in DSF space,
    excludes glass and skipped subsections, and keeps only `route.selected` triangles for
    alpha-clipped (`clip >= 0`) decal routes."""
    verts = [
        carbin.Vertex((0.0, 0.0, 0.0), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((1.0, 0.0, 0.0), (1.0, 0.0), (1.0, 0.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((0.0, 1.0, 0.0), (0.0, 1.0), (0.0, 1.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((1.0, 1.0, 0.0), (1.0, 1.0), (1.0, 1.0), (0.0, 0.0, 1.0)),
    ]
    sub_glass = carbin.SubSection("window", 0, 4, (0.0, 1.0, 0.0, 1.0), [0, 1, 2])
    sub_opaque = carbin.SubSection("black_glass", 0, 4, (0.0, 1.0, 0.0, 1.0), [0, 1, 2])
    sub_decal = carbin.SubSection("cockpit_badge", 0, 4, (0.0, 1.0, 0.0, 1.0), [0, 1, 2, 1, 3, 2])
    sub_skip = carbin.SubSection("skip_me", 0, 4, (0.0, 1.0, 0.0, 1.0), [0, 1, 2])
    sec = carbin.Section(
        "interior",
        (0.0, 0.0, 0.0),
        (0.0, 0.0, 0.0),
        (1.0, 1.0, 1.0),
        lod0_vertices=verts,
        subsections=[sub_glass, sub_opaque, sub_decal, sub_skip],
    )

    mat_map = {
        "window": glass.INTERIOR_GLASS,
        "black_glass": b"INTERIOR",
        "cockpit_badge": b"DECALMAT",
        "skip_me": None,
    }
    binding = SimpleNamespace(material=lambda _s, sub, _sh: mat_map[sub.material])
    decal_plan = SimpleNamespace(
        routes={id(sub_decal): SimpleNamespace(selected=np.array([True, False]))},
        sub_info={id(sub_decal): ("badge", "fam")},
        materials={"badge": ("fam", SimpleNamespace(clip=0.5))},
    )
    place = SimpleNamespace(point=lambda p: (-p[0], p[1] + 1.0, -p[2]))
    shared = {"glass": glass.INTERIOR_GLASS}

    occ = ci._cockpit_occluder_tris([sec], [], 1, place, binding, shared, decal_plan)
    assert occ is not None and occ.shape == (2, 3, 3)  # 1 opaque + 1 selected decal tri
    assert np.allclose(occ[:, :, 1].min(), 1.0)  # transformed into DSF space (+1 on y)

    # No glass subsection -> fast None return
    sec_noglass = carbin.Section(
        "interior", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0), lod0_vertices=verts, subsections=[sub_opaque]
    )
    assert ci._cockpit_occluder_tris([sec_noglass], [], 1, place, binding, shared, None) is None


def test_cockpit_occluder_tris_excludes_steering_wheel_and_texturing_dropped():
    """Animated `steering_wheel` is never included as a static windscreen occluder,
    `binding.texturing._sub_dropped` alpha-cutout triangle indices are masked out,
    and a `Mock()` `binding.texturing` stays safe without dropping valid triangles."""
    from unittest import mock

    verts = [
        carbin.Vertex((0.0, 0.0, 0.0), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((1.0, 0.0, 0.0), (1.0, 0.0), (1.0, 0.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((0.0, 1.0, 0.0), (0.0, 1.0), (0.0, 1.0), (0.0, 0.0, 1.0)),
        carbin.Vertex((1.0, 1.0, 0.0), (1.0, 1.0), (1.0, 1.0), (0.0, 0.0, 1.0)),
    ]
    sub_glass = carbin.SubSection("window", 0, 4, (0.0, 1.0, 0.0, 1.0), [0, 1, 2])
    sub_wheel = carbin.SubSection("leather", 0, 4, (0.0, 1.0, 0.0, 1.0), [0, 1, 2, 1, 3, 2])
    sub_cut = carbin.SubSection("badge", 0, 4, (0.0, 1.0, 0.0, 1.0), [0, 1, 2, 1, 3, 2])
    sec_glass = carbin.Section(
        "glassF", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0), lod0_vertices=verts, subsections=[sub_glass]
    )
    sec_wheel = carbin.Section(
        "Steering_Wheel",
        (0.0, 0.0, 0.0),
        (0.0, 0.0, 0.0),
        (1.0, 1.0, 1.0),
        lod0_vertices=verts,
        subsections=[sub_wheel],
    )
    sec_dash = carbin.Section(
        "interior", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0), lod0_vertices=verts, subsections=[sub_cut]
    )
    place = SimpleNamespace(point=lambda p: p)
    shared = {"glass": glass.INTERIOR_GLASS}

    def mat_fn(_s, sub, _sh):
        return glass.INTERIOR_GLASS if sub.material == "window" else b"INTERIOR"

    # 1. steering_wheel alone with glass -> None (completely excluded)
    binding_plain = SimpleNamespace(material=mat_fn)
    assert ci._cockpit_occluder_tris([sec_glass, sec_wheel], [], 1, place, binding_plain, shared, None) is None

    # 2. Texturing._sub_dropped drops tri 1 of sub_cut; steering_wheel still excluded -> 1 tri left
    tex = SimpleNamespace(_sub_dropped=lambda sid: {1} if sid == id(sub_cut) else None)
    binding_drop = SimpleNamespace(material=mat_fn, texturing=tex)
    occ = ci._cockpit_occluder_tris([sec_glass, sec_wheel, sec_dash], [], 1, place, binding_drop, shared, None)
    assert occ is not None and occ.shape == (1, 3, 3)

    # 3. Mock() texturing (returns a Mock from _sub_dropped) stays safe and keeps both tris
    binding_mock = SimpleNamespace(material=mat_fn, texturing=mock.Mock())
    occ_mock = ci._cockpit_occluder_tris([sec_glass, sec_wheel, sec_dash], [], 1, place, binding_mock, shared, None)
    assert occ_mock is not None and occ_mock.shape == (2, 3, 3)


def test_bvh_and_numpy_edge_grazing_parity():
    """Exact edge-grazing rays (just outside by 5e-8 vs just inside by 5e-8) agree
    between `_accel.ray_hits_bvh` and the pure-NumPy `_moller_trumbore_blocked` path."""
    from unittest import mock

    from dsfforza import _accel

    eye = np.array([0.0, 0.0, 0.0], dtype=np.float64)
    # Right triangle in z=0.5 plane: (0,0), (1,0), (0,1)
    tri = np.array([[[0.0, 0.0, 0.5], [1.0, 0.0, 0.5], [0.0, 1.0, 0.5]]], dtype=np.float64)
    eps = 5e-8
    # Endpoints at z=1.0 (so intersection at z=0.5 has t=0.5); coordinates at z=0.5 are half of (x, y)
    pts = np.array(
        [
            [2 * (-eps), 2 * 0.25, 1.0],  # u = -eps (strictly outside)
            [2 * (+eps), 2 * 0.25, 1.0],  # u = +eps (strictly inside)
            [2 * 0.25, 2 * (-eps), 1.0],  # v = -eps (strictly outside)
            [2 * 0.25, 2 * (+eps), 1.0],  # v = +eps (strictly inside)
            [2 * (0.5 + eps), 2 * 0.5, 1.0],  # u + v = 1 + eps (strictly outside)
            [2 * (0.5 - eps), 2 * 0.5, 1.0],  # u + v = 1 - eps (strictly inside)
        ],
        dtype=np.float64,
    )
    expected = np.array([False, True, False, True, False, True], dtype=bool)
    got_bvh = glass._ray_blocked_by_occluders(eye, pts, tri)
    with mock.patch.object(_accel, "load", return_value=None):
        got_py = glass._ray_blocked_by_occluders(eye, pts, tri)
    assert got_bvh is not None and got_py is not None
    assert np.array_equal(got_bvh, expected)
    assert np.array_equal(got_py, expected)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("OK")
