"""Lens technique predicates, lens_filter, tiling lamp UV unwrap, and _geom.texels_many tests.

uv run python tests/test_lenses.py     # or every test: uv run python -m tests
"""

from __future__ import annotations

import numpy as np

from dsfforza.convert import _geom, lenses
from dsfforza.convert import dsf_materials as dm
from dsfforza.convert import forza_materials as fm
from dsfforza.formats import carbin


def _quad(
    name: str, material: str, z: float, u0: float, u1: float, x: float = 0.0, normal=(0.0, 0.0, 1.0)
) -> carbin.Section:
    pts = [(x - 0.1, 0.4, z), (x + 0.1, 0.4, z), (x - 0.1, 0.6, z), (x + 0.1, 0.6, z)]
    uvs = [(u0, 0.0), (u1, 0.0), (u0, 1.0), (u1, 1.0)]
    verts = [carbin.Vertex(p, uv, (0, 0), normal) for p, uv in zip(pts, uvs)]
    sub = carbin.SubSection(material, 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2, 2, 1, 3])
    return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub])


def _strip(us, vs) -> carbin.Section:
    """Quads side by side along x sharing their edges: corner k at u us[k] (v vs[0] below,
    vs[1] above)."""
    verts = []
    for k, u in enumerate(us):
        verts += [carbin.Vertex((0.1 * k, 0.4, -1.0), (u, vs[0]), (0, 0), (0, 0, 1))]
        verts += [carbin.Vertex((0.1 * k, 0.6, -1.0), (u, vs[1]), (0, 0), (0, 0, 1))]
    idx = []
    for k in range(len(us) - 1):
        a, b, c, d = 2 * k, 2 * k + 1, 2 * k + 2, 2 * k + 3
        idx += [a, c, b, b, c, d]
    sub = carbin.SubSection("textured_reflector", 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, idx)
    return carbin.Section("body", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub])


def test_lens_techniques():
    assert lenses.is_lens_technique("detail_glass_clear")
    assert lenses.is_lens_technique("detail_glass_amber")
    assert lenses.is_lens_technique("detail_glass_red")
    assert not lenses.is_lens_technique("lights_gls_tail_light")
    assert not lenses.is_lens_technique("glass")
    assert lenses.is_glass_technique("lights_gls_oldhead") and lenses.is_glass_technique("lights_glass")
    assert lenses.is_glass_technique("detail_glass_clear")
    assert not lenses.is_glass_technique("tail_light")


def test_lens_filter():
    # Red lens filter: DarkValues + (LightValues - DarkValues) * L.r on red, L.g and L.b kept.
    red = {"detail_glass_red": {"DarkValues": 0.1, "LightValues": 0.5}}
    f = lenses.lens_filter("detail_glass_red", (155, 0, 2), red)
    assert abs(f[0] - (0.1 + 0.4 * (155 / 255) ** 2)) < 1e-6 and f[1] == 0 and abs(f[2] - (2 / 255) ** 2) < 1e-6
    # Clear lens filter: L + sRGB_to_linear(0.2) = L + 0.0331 (Normal.xml's GlassColor).
    f = lenses.lens_filter("detail_glass_clear", (128, 255, 0), {})
    floor = ((0.2 + 0.055) / 1.055) ** 2.4
    assert abs(f[0] - ((128 / 255) ** 2 + floor)) < 1e-6 and f[1] == 1.0 and abs(f[2] - floor) < 1e-6
    f = lenses.lens_filter("detail_glass_amber", (0, 0, 0), {"detail_glass_amber": {"GlassColor": (0.5, 0.0, 0.0, 1)}})
    assert abs(f[0] - ((0.5 + 0.055) / 1.055) ** 2.4) < 1e-6 and f[1] == 0


def test_tiling_lamp_part_unwrapped():
    # The Mustang GT 05's head lamp bowls: every triangle inside one tile (here tile 3).
    bowl = _quad("body", "textured_reflector", -1.0, 3.1, 3.4)
    m = fm.resolve(bowl, bowl.subsections[0])
    assert m.kind == "tiling"
    got = dm.unwrap_tiles(bowl, bowl.subsections[0], m)
    assert got is not None and got.kind == "textured"
    pool = bowl.vertices_for(bowl.subsections[0])
    us = sorted({round(got.uv(v.uv0)[0], 6) for v in pool})
    assert us == [0.1, 0.4], us
    assert abs(got.bounds[0] - 0.1) < 1e-6 and abs(got.bounds[2] - 0.4) < 1e-6
    # Triangles mostly across a tile edge can't be laid on the atlas: one flat colour.
    edge = _strip([2.6, 3.4], (-0.4, 0.4))
    assert dm.unwrap_tiles(edge, edge.subsections[0], fm.resolve(edge, edge.subsections[0])) is None
    # A little past the edge (a fifth of the quad's UV area): clamped into the tile.
    edge = _quad("body", "textured_reflector", -1.0, 2.9, 3.4)
    got = dm.unwrap_tiles(edge, edge.subsections[0], fm.resolve(edge, edge.subsections[0]))
    assert got is not None
    raw = [[edge.lod_vertices[i].uv0 for i in t] for t in edge.subsections[0].triangles()]
    assert [round(u, 6) for u, _ in got.triangle(raw[0])] == [0.0, 0.4, 0.0]
    # One of many is clamped into its tile.
    sections = [_quad("body", "textured_reflector", -1.0, 3.1 + 0.01 * k, 3.2 + 0.01 * k) for k in range(10)]
    sections.append(_quad("body", "textured_reflector", -1.0, 3.9, 4.05))
    verts, idx = [], []
    for q in sections:
        idx += [len(verts) + i for i in q.subsections[0].indices]
        verts += q.lod_vertices
    sub = carbin.SubSection("textured_reflector", 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, idx)
    many = carbin.Section("body", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub])
    got = dm.unwrap_tiles(many, sub, fm.resolve(many, sub))
    assert got is not None
    assert all(0.0 <= got.uv(v.uv0)[0] <= 1.0 for v in verts)


def test_tiling_mesh_across_a_tile_edge():
    # A reflector mesh continuous across u = 1 (the KIA Forte Koup's bowls, issue #189): the
    # vertex on the edge is in triangles of tiles 0 and 1. Each triangle is laid from its own
    # tile, and the vertex has a UV in each (the tile is in the vertex tag).
    strip = _strip([0.8, 1.0, 1.2, 1.4], (1.1, 1.3))
    sub = strip.subsections[0]
    m = fm.resolve(strip, sub)
    assert m.kind == "tiling"
    got = dm.unwrap_tiles(strip, sub, m)
    assert got is not None and got.collapse is None
    raw = [[strip.lod_vertices[i].uv0 for i in t] for t in sub.triangles()]
    assert got.tile(raw[0]) == (0, 1) and got.tile(raw[2]) == (1, 1)
    assert [round(u, 6) for u, _ in got.triangle(raw[0])] == [0.8, 1.0, 0.8]
    assert [round(u, 6) for u, _ in got.triangle(raw[2])] == [0.0, 0.2, 0.0]
    assert [round(v, 6) for _, v in got.triangle(raw[2])] == [0.1, 0.1, 0.3]


def test_coarse_lod_drifting_over_the_tile_edge():
    # Issue #229: the Dodge Viper SRT-10 03's LOD 5 reflector (u -0.06 to 0.15) while its finer
    # LODs lie inside tile 0 (u 0.01 to 0.84). Half its UV area past the edge was one flat
    # colour; laid triangle by triangle it samples the reflector as the finer LODs do.
    def part(fine_us, coarse_us):
        fine, coarse = _strip(fine_us, (0.2, 0.4)), _strip(coarse_us, (-0.4, 0.4))
        n = len(fine.lod_vertices)
        sub5 = carbin.SubSection(
            "textured_reflector", 5, 4, (0.0, 1.0, 0.0, 1.0) * 2, [i + n for i in coarse.subsections[0].indices]
        )
        verts = fine.lod_vertices + coarse.lod_vertices
        return carbin.Section(
            "body", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[fine.subsections[0], sub5]
        ), sub5

    section, sub5 = part([0.1, 0.3, 0.6], [-0.4, 0.4])
    assert fm.resolve(section, sub5).kind == "tiling"
    got = dm.unwrap_tiles(section, sub5, fm.resolve(section, sub5))
    assert got is not None and got.kind == "textured" and got.drifted
    # Without finer LODs, or with finer LODs that tile themselves, it stays one colour.
    alone = _strip([-0.4, 0.4], (-0.4, 0.4))
    assert dm.unwrap_tiles(alone, alone.subsections[0], fm.resolve(alone, alone.subsections[0])) is None
    section, sub5 = part([0.8, 1.6, 2.4], [-0.4, 0.4])
    assert dm.unwrap_tiles(section, sub5, fm.resolve(section, sub5)) is None


def test_tiling_streak_laid_on_one_column():
    # The Shelby GT500 13's tail strips: a band repeated many times along u (here 5 tiles a
    # triangle), inside one tile along v. Laid on the column closest to each row's mean.
    strip = _strip([0.0, 5.0, 10.0, 15.0], (0.5, 0.75))
    sub = strip.subsections[0]
    m = fm.resolve(strip, sub)
    image = np.zeros((8, 8, 4), np.uint8)
    image[4:6, :, 0] = 100
    image[4:6, 3, 0] = 80
    image[4:6, 5, 0] = 98  # nearest the rows' mean (89.75)
    image[4:6, 6, 0] = 40
    got = dm.unwrap_tiles(strip, sub, m, image)
    assert got is not None and got.collapse == (0, 5.5 / 8), got.collapse
    raw = [[strip.lod_vertices[i].uv0 for i in t] for t in sub.triangles()]
    assert all(u == 5.5 / 8 for u, _ in got.triangle(raw[1]))
    assert sorted({round(v, 6) for _, v in got.triangle(raw[1])}) == [0.5, 0.75]
    # Without the atlas: the middle column.
    assert dm.unwrap_tiles(strip, sub, m).collapse == (0, 0.5)


def _random_uv_triangles(rng, n: int, width: int, height: int) -> np.ndarray:
    kind = rng.integers(0, 8, size=n)
    a = rng.uniform(-0.3, 1.3, (n, 2)) * (width, height)
    size = np.where(kind[:, None] < 2, 0.3, np.where(kind[:, None] < 5, 3.0, 30.0))
    pts = a[:, None] + rng.normal(0, 1, (n, 3, 2)) * size[:, :, None]
    pts[kind == 5, 2] = pts[kind == 5, 0]
    pts[kind == 6] = np.round(pts[kind == 6])
    pts[kind == 7, :, 1] = pts[kind == 7, :1, 1] + 1e-11 * rng.normal(size=(int((kind == 7).sum()), 3))
    return pts


def test_texels_many_matches_texels():
    rng = np.random.default_rng(4)
    for case in range(10):
        width, height = int(rng.choice([4, 64, 512])), int(rng.choice([4, 64, 256]))
        pts = _random_uv_triangles(rng, int(rng.choice([0, 1, 2, 500, 3000])), width, height)
        chunk = 40 if case == 2 else _geom.TEXELS_CHUNK
        one_by_one = (256, 0, 10**9)[case % 3]
        batch_min = (8, 0, 1)[case % 3]
        ix, iy, bary, at = _geom.texels_many(pts, chunk=chunk, one_by_one=one_by_one, batch_min=batch_min)
        assert len(at) == len(pts) + 1 and at[0] == 0 and at[-1] == len(ix) == len(iy) == len(bary)
        for k, tri in enumerate(pts):
            want = _geom.texels(tri.copy())
            got = (ix[at[k] : at[k + 1]], iy[at[k] : at[k + 1]], bary[at[k] : at[k + 1]])
            for g, w in zip(got, want, strict=True):
                assert g.dtype == w.dtype and np.array_equal(g, w), (case, k, tri)


def test_texels_many_non_finite_raises_as_texels():
    pts = np.array([[[0.0, 0.0], [4.0, 0.0], [0.0, 4.0]], [[np.nan, 0.0], [1.0, 1.0], [0.0, 2.0]]])
    for fn in (_geom.texels_many, lambda p: [_geom.texels(t) for t in p]):
        try:
            fn(pts)
        except ValueError:
            continue
        raise AssertionError("no error")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("ok")
