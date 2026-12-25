"""cutout's marching squares and ear clipping give what the original loops gave (kept
here as references) on random masks and blobs.

    uv run python tests/test_cutout.py      # or every test: uv run python -m tests
"""

from __future__ import annotations

import random

from dsfforza.convert import cutout


def _loops_reference(mask):
    """The original per-cell marching squares."""
    h = len(mask)
    w = len(mask[0]) if h else 0

    def at(x, y):
        return 0 <= x < w and 0 <= y < h and bool(mask[y][x])

    nxt = {}
    for y in range(-1, h):
        for x in range(-1, w):
            a, b, c, d = at(x, y), at(x + 1, y), at(x + 1, y + 1), at(x, y + 1)
            if a == b == c == d:
                continue
            top, right = (2 * x + 1, 2 * y), (2 * x + 2, 2 * y + 1)
            bottom, left = (2 * x + 1, 2 * y + 2), (2 * x, 2 * y + 1)
            code = a * 8 + b * 4 + c * 2 + d
            table = {
                1: [(left, bottom)],
                2: [(bottom, right)],
                3: [(left, right)],
                4: [(right, top)],
                5: [(left, top), (right, bottom)],
                6: [(bottom, top)],
                7: [(left, top)],
                8: [(top, left)],
                9: [(top, bottom)],
                10: [(top, right), (bottom, left)],
                11: [(top, right)],
                12: [(right, left)],
                13: [(right, bottom)],
                14: [(bottom, left)],
            }
            nxt.update(table[code])
    loops = []
    while nxt:
        start, cur = next(iter(nxt.items()))
        del nxt[start]
        loop = [start]
        while cur != start:
            loop.append(cur)
            cur = nxt.pop(cur, None)
            if cur is None:
                loop = []
                break
        if len(loop) >= 3:
            loops.append([(k[0] / 2 + 0.5, k[1] / 2 + 0.5) for k in reversed(loop)])
    return loops


def _ear_clip_reference(poly):
    """The original ear clipping, with _point_in_tri per vertex."""
    idx = list(range(len(poly)))
    tris = []
    guard = 0
    while len(idx) > 3:
        guard += 1
        if guard > 4 * len(poly) * len(poly):
            return None
        found = False
        n = len(idx)
        for k in range(n):
            i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % n]
            a, b, c = poly[i0], poly[i1], poly[i2]
            if cutout._cross(a, b, c) <= 1e-12:
                continue
            if any(
                cutout._point_in_tri(poly[j], a, b, c) and poly[j] not in (a, b, c)
                for j in idx
                if j not in (i0, i1, i2)
            ):
                continue
            tris.append((a, b, c))
            idx.pop(k)
            found = True
            break
        if not found:
            flat = [
                k
                for k in range(n)
                if abs(cutout._cross(poly[idx[k - 1]], poly[idx[k]], poly[idx[(k + 1) % n]])) <= 1e-12
            ]
            if not flat:
                return None
            idx.pop(flat[0])
    if len(idx) == 3 and cutout._cross(poly[idx[0]], poly[idx[1]], poly[idx[2]]) > 1e-12:
        tris.append(tuple(poly[i] for i in idx))
    return tris


def _masks():
    rng = random.Random(7)
    for trial in range(150):
        h, w = rng.randint(0, 30), rng.randint(1, 40)
        if trial % 3 == 0 and h > 4:  # a blob with specks
            cx, cy, r = rng.uniform(0, w), rng.uniform(0, h), rng.uniform(2, 12)
            yield [[(x - cx) ** 2 + (y - cy) ** 2 < r * r or rng.random() < 0.05 for x in range(w)] for y in range(h)]
        else:
            density = rng.random()
            yield [[rng.random() < density for _ in range(w)] for _ in range(h)]
    yield []
    yield [[True]]


def test_loops_and_ear_clipping_match_the_original_loops():
    for mask in _masks():
        loops = cutout._loops(mask)
        assert loops == _loops_reference(mask)
        for loop in loops:
            flipped = [(x, -y) for x, y in loop]
            for tolerance in (0.75, 0.0):
                poly = cutout._drop_collinear(cutout._simplify(flipped, tolerance) if tolerance else flipped)
                assert cutout._ear_clip(poly) == _ear_clip_reference(poly)


def _masks_with_holes():
    rng = random.Random(3)
    for _ in range(120):
        h, w = rng.randint(8, 60), rng.randint(8, 60)
        cx, cy = rng.uniform(0, w), rng.uniform(0, h)
        r = rng.uniform(3, 30)
        holes = [(rng.uniform(0, w), rng.uniform(0, h), rng.uniform(0.5, 6)) for _ in range(rng.randint(1, 12))]
        yield [
            [
                (
                    (x - cx) ** 2 + (y - cy) ** 2 < r * r
                    and not any((x - hx) ** 2 + (y - hy) ** 2 < hr * hr for hx, hy, hr in holes)
                )
                or rng.random() < 0.02
                for x in range(w)
            ]
            for y in range(h)
        ]


def test_mask_triangles_with_holes_match_the_original_ear_clipping():
    # Bridged outlines (holes joined in) are where ears are blocked by far parts of the outline.
    bridged = 0
    for mask in _masks_with_holes():
        got = cutout.mask_triangles(mask, 0.5, -2.0)
        ears = cutout._ear_clip
        cutout._ear_clip = _ear_clip_reference
        try:
            want = cutout.mask_triangles(mask, 0.5, -2.0)
        finally:
            cutout._ear_clip = ears
        assert got == want
        bridged += sum(1 for loop in cutout._loops(mask) if cutout._area([(x, -y) for x, y in loop]) < 0)
    assert bridged > 60, bridged


def _make_badge_section(uv_pts, size=64, lod=1):
    from dsfforza.formats import carbin

    verts = [
        carbin.Vertex(
            (u / size, v / size, 0.0),
            (u / size, v / size),
            (0.5, 0.5),
            (0.0, 0.0, 1.0),
            bytes((100, 1, 2, 3)),
        )
        for u, v in uv_pts
    ]
    transform = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
    sub = carbin.SubSection("badge", lod, 4, transform, [0, 1, 2])
    return carbin.Section("body", (0, 0, 0), (0, 0, 0), (1, 1, 1), verts, [], [sub])


def _make_atlas(size, pred):
    data = bytearray()
    for y in range(size):
        for x in range(size):
            a = 255 if pred(x, y) else 0
            data += bytes((200, 30, 30, a))

    class FakeAtlases:
        def get(self, _family):
            return (size, size, data)

    return FakeAtlases()


def test_partial_triangle_with_low_hidden_share_or_few_texels_is_cut():
    """Forza's alpha test hides every texel < 128: triangles with <20% hidden or <8
    texels must still be cut whenever 0 < passed < inside, while 0- and 1-centre
    triangles (no partial mix possible) stay untouched in both Python and _accel paths
    (issue #530)."""
    import contextlib
    from unittest import mock

    from dsfforza import _accel

    # 1. Large triangle (~128 texel centres) with only 2 hidden texels (~1.5% < old 20%)
    sec_low = _make_badge_section([(8.0, 8.0), (24.0, 8.0), (8.0, 24.0)])
    atl_low = _make_atlas(64, lambda x, y: not (x == 10 and y in (10, 11)))

    # 2. Small triangle (6 texel centres < old 8), 5 passing and 1 hidden
    sec_small = _make_badge_section([(10.0, 10.0), (13.0, 10.0), (10.0, 13.0)])
    atl_small = _make_atlas(64, lambda x, y: not (x == 10 and y == 10))

    # 3. 0 texel centres inside (sliver between centres) -> untouched
    sec_zero = _make_badge_section([(10.0, 10.0), (10.4, 10.0), (10.0, 10.4)])
    atl_zero = _make_atlas(64, lambda x, y: (x + y) % 2 == 0)

    # 4. 1 texel centre inside (10.5, 10.5) -> either all-pass or all-hide, untouched
    sec_one = _make_badge_section([(10.2, 10.2), (10.9, 10.2), (10.2, 10.9)])
    atl_one = _make_atlas(64, lambda x, y: x == 10 and y == 10)

    backends = [False, True] if _accel.load() is not None else [False]
    for use_accel in backends:
        ctx = mock.patch.object(_accel, "load", return_value=None) if not use_accel else contextlib.nullcontext()
        with ctx:
            (out_low,), rep_low = cutout.cut_alpha_tested([sec_low], atl_low)
            assert rep_low["body/badge"]["cut"] == 1
            assert out_low.subsections[0].triangles()

            (out_small,), rep_small = cutout.cut_alpha_tested([sec_small], atl_small)
            assert rep_small["body/badge"]["cut"] == 1
            assert out_small.subsections[0].triangles()

            (out_zero,), rep_zero = cutout.cut_alpha_tested([sec_zero], atl_zero)
            assert out_zero is sec_zero and rep_zero == {}

            (out_one,), rep_one = cutout.cut_alpha_tested([sec_one], atl_one)
            assert out_one is sec_one and rep_one == {}


def test_native_badge_skips_body_edge_survey():
    from unittest.mock import patch

    from dsfforza.convert import decals

    sec = _make_badge_section([(10.0, 10.0), (13.0, 10.0), (10.0, 13.0)])
    with patch.object(cutout, "_lod_scales") as scales:
        (out,), report = cutout.cut_alpha_tested([sec], _make_atlas(64, lambda x, y: x > y), native=decals.CUTOUT)
    scales.assert_not_called()
    assert out is sec and report == {}


def test_zero_sized_atlas_is_skipped_without_error():
    """Defensive guard: a synthetic zero-sized atlas must not raise ZeroDivisionError."""
    sec = _make_badge_section([(10.0, 10.0), (13.0, 10.0), (10.0, 13.0)])

    class EmptyAtlas:
        def get(self, _family):
            return (0, 0, b"")

    (out,), rep = cutout.cut_alpha_tested([sec], EmptyAtlas())
    assert out is sec and rep == {}


def test_all_passing_inside_triangle_is_untouched_with_transparent_neighbours():
    """A triangle whose interior texel centres all pass (passed == inside) must NOT be
    cut even when transparent texels lie inside its MASK_MARGIN bounding box, in both
    pure-Python and native-accel paths."""
    import numpy as np

    from dsfforza import _accel

    # Triangle covers texel centres inside x in [16..24], y in [16..24];
    # atlas is opaque on [15..25]x[15..25] and transparent outside (inside MASK_MARGIN=2).
    sec = _make_badge_section([(16.0, 16.0), (24.0, 16.0), (16.0, 24.0)])
    atl = _make_atlas(64, lambda x, y: 15 <= x <= 25 and 15 <= y <= 25)
    (out,), rep = cutout.cut_alpha_tested([sec], atl)
    assert out is sec
    assert rep == {}

    # Verify _tri_mask (Python) and _accel.cutout_tri (C++, if built) agree directly
    w, h, rgba = atl.get("nodamage")
    alpha_pass = np.frombuffer(rgba, dtype=np.uint8)[3::4].reshape(h, w) >= cutout.ALPHA_PASS
    pts = [(16.0, 16.0), (24.0, 16.0), (16.0, 24.0)]
    assert cutout._tri_mask(alpha_pass, (w, h), pts) is None
    if _accel.load() is not None:
        # Both literal 0.0 (native passed_n == inside_n check) and the caller fallback
        # must skip all-passing triangles.
        for min_hidden in (0.0, 0.5 / (w * h)):
            res = _accel.cutout_tri(
                alpha_pass,
                pts,
                cutout.CUT_TOLERANCE,
                min_hidden,
                cutout.CUT_MIN_TEXELS,
                cutout.MASK_MARGIN,
            )
            assert res is not None and res[0] == 0


def _make_body_tri(scale: float, lod: int, material: str = "body"):
    from dsfforza.formats import carbin

    verts = [
        carbin.Vertex((0.0, 0.0, 0.0), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0), b"\x64\x00\x00\x00"),
        carbin.Vertex((scale, 0.0, 0.0), (1.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0), b"\x64\x00\x00\x00"),
        carbin.Vertex((0.0, scale, 0.0), (0.0, 1.0), (0.0, 0.0), (0.0, 0.0, 1.0), b"\x64\x00\x00\x00"),
    ]
    transform = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
    sub = carbin.SubSection(material, lod, 4, transform, [0, 1, 2])
    return carbin.Section(f"sec_{material}_{lod}", (0, 0, 0), (0, 0, 0), (1, 1, 1), verts, [], [sub])


def test_lod_scales_matches_non_alpha_tested_edge_ratio():
    """_lod_scales measures mean edge length relative to the finest positive LOD across
    non-alpha-tested subsections only (ignoring badge geometry and LOD 0, flooring at 1.0)."""
    import math

    sections = [
        _make_body_tri(0.5, lod=0, material="body"),  # LOD 0 ignored as ref
        _make_body_tri(1.0, lod=1, material="body"),
        _make_body_tri(2.0, lod=3, material="body"),
        _make_body_tri(4.5, lod=5, material="body"),
        _make_body_tri(0.25, lod=2, material="body"),  # shorter than ref -> floored at 1.0
        _make_body_tri(99.0, lod=3, material="badge"),  # alpha-tested -> ignored
    ]
    scales = cutout._lod_scales(sections)
    assert math.isclose(scales[1], 1.0)
    assert math.isclose(scales[2], 1.0)
    assert math.isclose(scales[3], 2.0)
    assert math.isclose(scales[5], 4.5)
    assert 0 not in scales

    # Only alpha-tested or degenerate zero-edge sections -> empty map (caller defaults to 1.0)
    assert cutout._lod_scales([_make_body_tri(1.0, lod=1, material="badge")]) == {}
    assert cutout._lod_scales([_make_body_tri(0.0, lod=1, material="body")]) == {}
    # Non-finite coordinates in a triangle are ignored so tolerance never becomes inf/NaN
    inf_sec = _make_body_tri(float("inf"), lod=3, material="body")
    nan_sec = _make_body_tri(float("nan"), lod=3, material="body")
    scales_nf = cutout._lod_scales([_make_body_tri(1.0, lod=1), _make_body_tri(2.0, lod=3), inf_sec, nan_sec])
    assert math.isclose(scales_nf[3], 2.0)


def test_cut_alpha_tested_scales_tolerance_by_forza_lod_decimation():
    """Coarser Forza LODs simplify badge outlines by CUT_TOLERANCE * _lod_scales(sections),
    agreeing between pure-Python and native _accel paths (issue #530)."""
    import contextlib
    from unittest import mock

    from dsfforza import _accel

    # Jagged circular blob with many staircase vertices so a larger tolerance simplifies more.
    atl = _make_atlas(64, lambda x, y: (x - 32.0) ** 2 + (y - 32.0) ** 2 <= 18.0**2)
    badge_lod1 = _make_badge_section([(4.0, 4.0), (60.0, 4.0), (4.0, 60.0)], size=64, lod=1)
    badge_lod3 = _make_badge_section([(4.0, 4.0), (60.0, 4.0), (4.0, 60.0)], size=64, lod=3)
    body_lod1 = _make_body_tri(1.0, lod=1, material="body")
    body_lod3 = _make_body_tri(3.0, lod=3, material="body")  # 3x coarser -> tol = 1.5

    results = []
    backends = [False, True] if _accel.load() is not None else [False]
    for use_accel in backends:
        ctx = mock.patch.object(_accel, "load", return_value=None) if not use_accel else contextlib.nullcontext()
        with ctx:
            _, rep1 = cutout.cut_alpha_tested([body_lod1, body_lod3, badge_lod1], atl, lods={1})
            _, rep3 = cutout.cut_alpha_tested([body_lod1, body_lod3, badge_lod3], atl, lods={3})
            # One-shot generator input is not exhausted by _lod_scales before cutting
            out_gen, rep3_gen = cutout.cut_alpha_tested((s for s in (body_lod1, body_lod3, badge_lod3)), atl, lods={3})
            assert len(out_gen) == 3 and rep3_gen == rep3
            _, rep3_no_body = cutout.cut_alpha_tested([badge_lod3], atl, lods={3})
            # LOD 3 with 3x coarser body produces fewer triangles than LOD 1 (tol 1.5 vs 0.5)
            assert rep3["body/badge"]["made"] < rep1["body/badge"]["made"]
            # Without body LODs, LOD 3 defaults to scale 1.0 and matches LOD 1 exactly
            assert rep3_no_body["body/badge"]["made"] == rep1["body/badge"]["made"]
            results.append((rep1["body/badge"]["made"], rep3["body/badge"]["made"]))
    if len(results) == 2:
        assert results[0] == results[1]


def test_multi_lod_later_uncut_subsection_preserves_report_stats():
    """A later uncut subsection sharing (section.name, sub.material) (e.g. LOD 5 after LOD 1)
    must not pop accumulated report stats (issue #1051)."""
    import contextlib
    from unittest import mock

    from dsfforza import _accel
    from dsfforza.formats import carbin

    # LOD 1 covers a mix of passing and hidden texels -> cut; LOD 5 sits wholly on passing texels -> uncut.
    atl = _make_atlas(64, lambda x, _y: x >= 20)
    verts = [
        carbin.Vertex((u / 64, v / 64, 0.0), (u / 64, v / 64), (0.5, 0.5), (0.0, 0.0, 1.0), bytes((100, 1, 2, 3)))
        for u, v in [(10.0, 10.0), (30.0, 10.0), (10.0, 30.0), (24.0, 10.0), (40.0, 10.0), (24.0, 30.0)]
    ]
    xform = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
    sub_lod1 = carbin.SubSection("badge", 1, 4, xform, [0, 1, 2])
    sub_lod5 = carbin.SubSection("badge", 5, 4, xform, [3, 4, 5])
    sec = carbin.Section("body", (0, 0, 0), (0, 0, 0), (1, 1, 1), verts, [], [sub_lod1, sub_lod5])

    backends = [False, True] if _accel.load() is not None else [False]
    for use_accel in backends:
        ctx = mock.patch.object(_accel, "load", return_value=None) if not use_accel else contextlib.nullcontext()
        with ctx:
            (out,), rep = cutout.cut_alpha_tested([sec], atl, lods={1, 5})
            assert "body/badge" in rep
            assert rep["body/badge"]["cut"] == 1
            assert rep["body/badge"]["made"] > 0
            assert rep["body/badge"]["area"] > 0.0
            assert out is not sec
            assert out.subsections[0] is not sub_lod1
            assert out.subsections[1] is sub_lod5

            # When no LOD cuts anything, the zero-cut entry is still omitted from the report.
            (out_only5,), rep_only5 = cutout.cut_alpha_tested([sec], atl, lods={5})
            assert out_only5 is sec
            assert rep_only5 == {}
