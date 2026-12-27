"""trim_art.triangle_cells gives what its np.mgrid form gave (kept here as the reference).

uv run python tests/test_trim_art.py      # or every test: uv run python -m tests
"""

from __future__ import annotations

import math
import random

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.convert import trim_art
from dsfforza.formats import carbin


def _triangle_cells_reference(shape, pts):
    """The original, with np.mgrid."""
    height, width = shape[:2]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    if not all(math.isfinite(c) for c in xs + ys):
        return np.zeros(0, dtype=int), np.zeros(0, dtype=int)
    x0, x1 = max(0, int(math.floor(min(xs)))), min(width, int(math.ceil(max(xs))) + 1)
    y0, y1 = max(0, int(math.floor(min(ys)))), min(height, int(math.ceil(max(ys))) + 1)
    area = (xs[1] - xs[0]) * (ys[2] - ys[0]) - (ys[1] - ys[0]) * (xs[2] - xs[0])
    if x0 < x1 and y0 < y1 and abs(area) > 1e-12:
        gy, gx = np.mgrid[y0:y1, x0:x1] + 0.5
        w0 = ((xs[1] - gx) * (ys[2] - gy) - (ys[1] - gy) * (xs[2] - gx)) / area
        w1 = ((xs[2] - gx) * (ys[0] - gy) - (ys[2] - gy) * (xs[0] - gx)) / area
        inside = (w0 >= 0) & (w1 >= 0) & (w0 + w1 <= 1)
        if inside.any():
            iy, ix = np.nonzero(inside)
            return iy + y0, ix + x0
    points = list(zip(xs, ys)) + [(sum(xs) / 3, sum(ys) / 3)]
    return (
        np.array([min(height - 1, max(0, int(y))) for _, y in points], dtype=int),
        np.array([min(width - 1, max(0, int(x))) for x, _ in points], dtype=int),
    )


def test_triangle_cells_match_the_mgrid_form():
    rng = random.Random(3)
    cases = [
        [(1.5, 1.5), (1.5, 1.5), (1.5, 1.5)],  # no area: corners and centroid
        [(float("nan"), 0.0), (0.0, 0.0), (1.0, 1.0)],  # non-finite: nothing
    ]
    for _ in range(3000):
        cx, cy, size = rng.uniform(-5, 260), rng.uniform(-5, 130), rng.choice((0.3, 1, 3, 10, 40))
        cases.append([(cx + rng.uniform(-size, size), cy + rng.uniform(-size, size)) for _ in range(3)])
    for pts in cases:
        (ys, xs), (ry, rx) = trim_art.triangle_cells((128, 256), pts), _triangle_cells_reference((128, 256), pts)
        assert ys.tolist() == ry.tolist() and xs.tolist() == rx.tolist() and ys.dtype == ry.dtype


def _surface_points_reference(tris, spacing: float):
    """The original, out of place."""
    if len(tris) == 0:
        return np.zeros((0, 3))
    lengths = np.linalg.norm(tris - np.roll(tris, -1, axis=1), axis=2)
    k = lengths.argmax(1)
    rows = np.arange(len(tris))
    a, b, c = tris[rows, k], tris[rows, (k + 1) % 3], tris[rows, (k + 2) % 3]
    base = lengths[rows, k]
    height = np.linalg.norm(np.cross(b - a, c - a), axis=1) / np.maximum(base, 1e-12)
    k1 = np.clip(np.ceil(base / spacing), 1, 400).astype(np.int64)
    k2 = np.clip(np.ceil(height / spacing), 1, 400).astype(np.int64)
    counts = (k1 + 1) * (k2 + 1)
    tri = np.repeat(rows, counts)
    local = np.arange(int(counts.sum())) - np.repeat(np.cumsum(counts) - counts, counts)
    s = (local % (k1 + 1)[tri]) / k1[tri]
    t = (local // (k1 + 1)[tri]) / k2[tri]
    s, t = s[:, None], t[:, None]
    return (1 - t) * (a[tri] + s * (b[tri] - a[tri])) + t * c[tri]


def _seen_from_outside_reference(occluders, candidates):
    """The original depth buffers (minimum.at on fresh arrays, the hole fill by np.min)."""
    if len(candidates) == 0:
        return np.zeros(0, bool)
    surface = np.concatenate(
        [_surface_points_reference(occluders, trim_art.VIEW_PIXEL * 0.7), candidates.reshape(-1, 3)]
    )
    centroid = candidates.mean(1, keepdims=True)
    probes = np.concatenate([centroid, candidates + (centroid - candidates) * 0.25], axis=1)
    seen = np.zeros(len(candidates), bool)
    for d in trim_art._view_directions():
        d = np.array(d)
        up = np.array([0.0, 1.0, 0.0]) if abs(d[1]) < 0.99 else np.array([0.0, 0.0, 1.0])
        right = np.cross(up, d)
        right /= np.linalg.norm(right)
        up = np.cross(d, right)
        sx, sy, depth = surface @ right, surface @ up, -(surface @ d)
        x0, y0 = sx.min(), sy.min()
        w = int((sx.max() - x0) / trim_art.VIEW_PIXEL) + 1
        h = int((sy.max() - y0) / trim_art.VIEW_PIXEL) + 1
        ix = ((sx - x0) / trim_art.VIEW_PIXEL).astype(int)
        iy = ((sy - y0) / trim_art.VIEW_PIXEL).astype(int)
        buffer = np.full(w * h, np.inf)
        np.minimum.at(buffer, iy * w + ix, depth)
        buffer = buffer.reshape(h, w)
        holes = np.isinf(buffer)
        if holes.any():
            padded = np.pad(buffer, 1, constant_values=np.inf)
            near = np.min([padded[dy : dy + h, dx : dx + w] for dy in range(3) for dx in range(3)], axis=0)
            buffer[holes] = near[holes]
        todo = ~seen
        p = probes[todo].reshape(-1, 3)
        px = np.clip(((p @ right - x0) / trim_art.VIEW_PIXEL).astype(int), 0, w - 1)
        py = np.clip(((p @ up - y0) / trim_art.VIEW_PIXEL).astype(int), 0, h - 1)
        visible = -(p @ d) <= buffer[py, px] + trim_art.VIEW_SLACK
        seen[np.flatnonzero(todo)] = visible.reshape(-1, probes.shape[1]).any(1)
        if seen.all():
            break
    return seen


def _scene(rng, n: int):
    """A box-shaped shell of n random triangles, with some inside it."""
    centres = rng.uniform(-1, 1, (n, 1, 3)) * np.array([0.9, 0.5, 2.0])
    outer = rng.random(n) < 0.7
    centres[outer] /= np.abs(centres[outer] / np.array([0.9, 0.5, 2.0])).max(axis=2, keepdims=True)
    return centres + rng.normal(0, 0.08, (n, 3, 3))


def test_seen_from_outside_matches_the_original_buffers():
    rng = np.random.default_rng(4)
    for n in (1, 60, 400):
        occluders = _scene(rng, n)
        assert (
            trim_art._surface_points(occluders, 0.014).tobytes()
            == _surface_points_reference(occluders, 0.014).tobytes()
        )
        candidates = occluders[rng.random(n) < 0.5]
        assert (
            trim_art.seen_from_outside(occluders, candidates) == _seen_from_outside_reference(occluders, candidates)
        ).all()
    assert len(trim_art.seen_from_outside(_scene(rng, 5), np.zeros((0, 3, 3)))) == 0


def _rows(n: int, rgb, alpha: int = 255) -> np.ndarray:
    """n texel rows (RGBA) of one colour, as triangles_texels gives them."""
    return np.tile(np.array([*rgb, alpha], dtype=np.int64), (n, 1))


def test_base_sampler_techniques_keep_or_judge():
    # Shaders that don't fetch baseSampler RGB stay on shared trim, except derived
    # procedural trims (`PROCEDURAL_TRIMS`) which emit their Forza shader colour when
    # native shared trim media is absent.
    for name in ("black", "black_glass", "black_glass_breakable", "bottom", "bottom_2", "undercarriage"):
        assert trim_art.keeps_trim(name), name
    for name in ("numberplate", "numplate", "mirrorLeft", "smooth_metal", "mottled", "cloth", "cloth2"):
        assert trim_art.keeps_trim(name), name
    assert trim_art.keeps_trim("grille1") and trim_art.keeps_trim("carbon_fiber")
    assert trim_art.keeps_trim("not_a_forza_technique")  # no verified atlas binding
    # Base-RGB shaders and derived procedural trims are handled by split_trim_art.
    for name in ("misc", "MISC", "frame", "matte_colors", "plastic2", "rotor"):
        assert not trim_art.keeps_trim(name), name
    # A chart cannot encode a live paint blend, a cutout or the brake tint.
    for name in ("weatherstrip", "engine", "cage", "race_kit_red", "dullplastic", "defrost_lines", "caliper", "hub"):
        assert trim_art.keeps_trim(name), name
    for name in ("rubber_trim", "rubber_trim_2", "bumper_frame"):
        assert name not in trim_art.BASE_RGB_TRIMS
        assert not trim_art.keeps_trim(name), name


def test_non_body_samplers_skip_trim_uv_analysis():
    from unittest.mock import patch

    from dsfforza.convert import plates

    # Both shader tables have six exterior chrome techniques, including badge_chrome.
    # FH1 numplate also has CubeScale but fetches LightsSampler. Only numberplate
    # is the plate geometry that plates.apply replaces.
    chrome = ("chrome", "chrome_2", "chrome_3", "chrome_bump", "lights_chrome", "badge_chrome")
    assert all(fm.classify(name)[0] == fm.CHROME for name in chrome)
    assert "numberplate" in plates.FORZA_PLATE_TECHNIQUES
    assert "numplate" not in plates.FORZA_PLATE_TECHNIQUES
    names = (*chrome, *plates.FORZA_PLATE_TECHNIQUES, "numplate", "smooth_metal", "dsf_trim_art~numplate")
    subs = [carbin.SubSection(name, 1, 4, (0, 1, 0, 1), [0, 1, 2]) for name in names]
    section = carbin.Section("body", (0, 0, 0), (0, 0, 0), (1, 1, 1), [], [], subs)
    with patch.object(fm, "resolve", side_effect=AssertionError("unrelated UVs")):
        out, report = trim_art.split_trim_art([section], None, settings={})
    assert out[0] is section and not report


def test_cells_match_dxt_encoder():
    from dsfforza.formats import dds

    rgb = np.arange(256, dtype=np.uint8)
    px = np.repeat(rgb[:, None, None], 16, axis=1).repeat(3, axis=2)
    blocks = dds._colour_blocks(px)
    for level, block in enumerate(blocks):
        r, g, b = trim_art.dxt_cell((level,) * 3)
        assert (r << 11 | g << 5 | b) == int.from_bytes(block[:2], "little")
        assert block[:2].tolist() == block[2:4].tolist()
    assert trim_art.TRIM_CELL == (3, 6, 3)
    assert not trim_art.is_varying(np.array([[22, 23, 24], [27, 26, 28]]))
    assert trim_art.is_varying(np.array([[24, 26, 24], [24, 27, 24]]))


def test_classify_charts_by_scaled_colour():
    def classify(rows, scale=1.0, **kwargs):
        return trim_art.classify_charts([[0]], rows, np.array([0, len(rows)]), scale, **kwargs)[0]

    assert classify(_rows(8, (24, 24, 24))) is None
    assert classify(_rows(8, (24, 24, 24)), glossy=True) == (trim_art.GLOSS, trim_art.TRIM_CELL)
    for rgb in ((12, 12, 12), (200, 200, 200), (24, 27, 24), (48, 24, 24)):
        assert classify(_rows(8, rgb)) == (trim_art.GREY, trim_art.dxt_cell(rgb))
    assert classify(_rows(8, (60, 60, 60)), 0.2) is None  # scaled to the trim cell
    assert classify(_rows(8, (200, 200, 200), alpha=0), glossy=True) == (trim_art.GREY, trim_art.dxt_cell((200,) * 3))
    grille = np.concatenate([_rows(6, (16, 16, 16)), _rows(2, (48, 48, 48))])
    assert classify(grille) == (trim_art.DETAIL, None)
    assert classify(grille, 0) == (trim_art.GREY, (0, 0, 0))
    art = np.concatenate([_rows(4, (240, 240, 240)), _rows(4, (20, 150, 40))])
    assert classify(art) == (trim_art.ART, None)
    assert classify(art, flat=True)[0] == trim_art.GREY
    image = np.zeros((8, 8, 4), np.uint8)
    none = trim_art.triangle_texels(image, [(float("inf"), 1.0), (2.0, 2.0), (1.0, 3.0)])
    assert len(none) == 0 and classify(none, glossy=True) is None


def test_shader_scale_defaults():
    assert fm.texel_scale({}, "rotor") == 0.6
    assert fm.texel_scale({}, "rotor", fm4=True) == 1.0
    assert fm.texel_scale({"rotor": {"PaintScale": 0.4}}, "rotor", fm4=True) == 0.4
    assert fm.texel_scale({"matte_colors": {"PaintScale": 0.1}}, "matte_colors") == 0.1
    # Shaders multiply by PaintScale / PristinePaintScale with no 4.0 upper clamp;
    # linear_to_srgb clamps the resulting output to [0, 1].
    assert fm.texel_scale({"misc": {"PaintScale": 4.821}}, "misc") == 4.821
    assert fm.texel_scale({"rotor": {"PaintScale": 5.0}}, "rotor", fm4=True) == 5.0
    assert fm.texel_scale({"frame": {"PristinePaintScale": 6.5}}, "frame") == 6.5
    assert fm.texel_scale({"misc": {"PaintScale": -1.0}}, "misc") == 0.0
    assert fm.scale_texels(np.array([0, 100, 255]), 5.0).tolist() == [0, 209, 255]
    assert "misc" not in fm.PAINT_TECHNIQUES


def test_chart_scale_matches_the_serialized_atlas():
    # Four significant digits change the green endpoint at this boundary.
    scale = 0.666666
    rgb = np.array([104, 105])
    name = fm.with_scale("dsf_trim_art", scale)
    stored = fm.family_scale(fm.scaled_family(fm.NODAMAGE, fm.technique_scale(name)[1]))
    assert stored == 0.6667
    assert fm.scale_texels(rgb, scale).tolist() == [86, 86]
    assert fm.scale_texels(rgb, stored).tolist() == [86, 87]
    rows = np.vstack([_rows(1, (c, c, c)) for c in rgb])
    result = trim_art.classify_charts([[0]], rows, np.array([0, 2]), scale)
    assert result == [(trim_art.ART, None)]


def _planned_trim(image, names, uvs, settings=None, *, native=()):
    from pathlib import Path
    from unittest.mock import patch

    from dsfforza.convert import dsf_materials as dm

    cache = fm.AtlasCache(Path())
    cache._cache[fm.NODAMAGE] = cache._cache[fm.LIGHTS] = (*image.shape[:2][::-1], bytearray(image.tobytes()))
    verts = []
    subs = []
    for name in names:
        start = len(verts)
        for j, uv in enumerate(uvs):
            i = len(verts) // 3
            pos = (i + (j % 3 == 1) * 0.5, 0, (j % 3 == 2) * 0.5)
            verts.append(carbin.Vertex(pos, uv, (0, 0), (0, 1, 0)))
        subs.append(carbin.SubSection(name, 1, 4, (0, 1, 0, 1), list(range(start, len(verts)))))
    section = carbin.Section("body", (0, 0, 0), (0, 0, 0), (1, 1, 1), verts, [], subs)
    (out,), _ = trim_art.split_trim_art([section], cache, settings=settings or {}, native=native)
    with (
        patch.object(fm, "AtlasCache", return_value=cache),
        patch.object(fm, "shader_settings", return_value=settings or {}),
    ):
        plan = dm.Texturing(Path()).plan([out], {1})
    return out, plan


def test_chart_alpha_precedes_scale_and_cell_rounding():
    # At scale 2, alpha 64 and white produce linear 128/255, sRGB 188.
    # Clamping scaled white first would give 137. Multiplying sRGB would give 128.
    rows = np.array([[255, 255, 255, a] for a in (0, 64, 255)], np.uint8)
    result = trim_art.classify_charts([[0], [1], [2], [3]], rows, np.array([0, 1, 2, 3, 3]), 2, premultiply=True)
    assert result == [(trim_art.GREY, trim_art.dxt_cell((v,) * 3)) for v in (0, 188, 255)] + [None]
    assert trim_art.classify_charts([[0, 1, 2]], rows, np.arange(4), 2, premultiply=True) == [(trim_art.ART, None)] * 3


def test_zero_alpha_trim_swatches_bypass_plain_paint():
    image = np.full((8, 8, 4), (255, 255, 255, 0), np.uint8)
    assert {
        "misc",
        "plastic",
        "plastic2",
        "embossed_plastic",
        "embossed_plastic2",
        "matte",
        "matte_colors",
        "matte_colors2",
        "rotor",
    } == trim_art.RGB_ONLY_TRIMS
    assert {"frame"} == trim_art.PREMUL_ALPHA_TRIMS
    names = sorted(trim_art.RGB_ONLY_TRIMS) + ["frame"]
    settings = {t: {"PaintScale": 1.0} for t in names}
    section, plan = _planned_trim(image, names, [(0.5, 0.5)] * 3, settings)
    for sub in section.subsections:
        m = plan.submaterial(section, sub)
        value = 0 if fm.technique_source(sub.material) == "frame" else 255
        assert m.colour == (value, value, value, 255)
        assert plan._convert_texel(m.family, *m.colour)[:3] == (value,) * 3


def test_trim_picture_gloss_and_flattening_share_shader_samples():
    # One atlas and identical UVs, but three different readings of white filler.
    image = np.full((8, 8, 4), (255, 255, 255, 0), np.uint8)
    image[:, 4:] = (200, 200, 200, 64)
    settings = {"misc": {"PaintScale": 1.0}, "frame": {"PristinePaintScale": 2.0}}
    section, plan = _planned_trim(image, ["misc", "frame"], [(0, 0), (1, 0), (0, 1)], settings)
    assert not plan.art_flat
    families = set()
    for sub in section.subsections:
        m = plan.submaterial(section, sub)
        families.add(m.family)
        assert m.kind == "textured"
        w, h, raw = plan.atlases.get(m.family)
        pixels = np.frombuffer(raw, np.uint8).reshape(h, w, 4)
        is_frame = fm.technique_source(sub.material) == "frame"
        expected = (0, 147) if is_frame else (255, 200)
        assert tuple(pixels[0, ::4, 1]) == expected
        gloss = plan._gloss_texels(section, sub, m, pixels)
        assert set(gloss[:, 1]) == set(expected)
        flat = plan._art_swatch(section, sub, m)
        assert flat.colour == (*map(round, gloss[:, :3].mean(0)), 255)
        assert tuple(plan._convert_texels_batch(m.family, pixels)[0, ::4, 1]) == expected
    assert len(families) == 2 and fm.NODAMAGE not in families
    assert plan.atlases.get(fm.NODAMAGE)[2] == image.tobytes()
    assert plan._convert_texel(fm.NODAMAGE, 255, 255, 255, 0) == plan.plain
    assert plan.render() == plan._render_texels()


def test_procedural_trims_preserve_gloss_with_derived_colour_when_media_missing():
    # When shared trim media is absent in a cache-only build (native does not include them),
    # rubber_trim* (DiffuseColor) and bumper_frame (bumper_frame.xds PWL mean (97, 97, 97))
    # emit solid swatches in their derived Forza colours and keep exterior gloss without
    # sampling nodamage.xds (even when nodamage.xds holds bright red or alpha-0 filler).
    names = ["rubber_trim", "rubber_trim_2", "bumper_frame"]
    image = np.zeros((32, 32, 4), np.uint8)
    image[..., :3] = (240, 10, 10)  # alpha 0 + bright red: must never be sampled
    settings = {
        "rubber_trim": {"SpecularAmount": 3.0},
        "rubber_trim_2": {"SpecularAmount": 3.0, "DiffuseColor.r": 0.2, "DiffuseColor.g": 0.2, "DiffuseColor.b": 0.2},
    }
    section, plan = _planned_trim(image, names, [(0.1, 0.1), (0.8, 0.1), (0.1, 0.8)], settings=settings)
    assert set(plan.gloss_report) == set(names)
    want_colours = {
        "rubber_trim": (38, 38, 38, 255),
        "rubber_trim_2": (51, 51, 51, 255),
        "bumper_frame": (97, 97, 97, 255),
    }
    for name, sub in zip(names, section.subsections, strict=True):
        assert name not in trim_art.BASE_RGB_TRIMS
        assert fm.technique_source(sub.material) == name
        assert fm.technique_colour(sub.material) == want_colours[name]
        assert fm.technique_grey(sub.material) is None
        assert id(sub) in plan.gloss
        assert id(sub) not in plan.art_flat
        subm = plan.submaterial(section, sub)
        assert subm.kind == "swatch"
        assert subm.colour == want_colours[name]
    # When native shared trim media IS present, split_trim_art skips them untouched.
    section_native, _ = _planned_trim(
        image, names, [(0.1, 0.1), (0.8, 0.1), (0.1, 0.8)], settings=settings, native=frozenset(names)
    )
    assert [s.material for s in section_native.subsections] == names


def test_stripe_masks_do_not_use_body_rgb():
    names = ["mottled", "cloth", "cloth2"]
    image = np.full((32, 32, 4), 255, np.uint8)
    image[8:, :, :3] = 0
    section, _ = _planned_trim(image, names, [(0.1, 0.1), (0.8, 0.1), (0.1, 0.8)])
    assert [s.material for s in section.subsections] == names


def test_picture_stays_textured_when_split_below_swatch_size():
    # ALF_GTA_65 body/frame leaves a detail footprint 1.883 x 0.330 reference texels.
    image = np.full((1024, 1024, 4), 255, np.uint8)
    image[105, 102:104, :3] = 16
    image[105, 104, :3] = 48
    points = [(102.15, 105.1), (104.033, 105.1), (102.15, 105.43), (500, 500), (510, 500), (500, 510)]
    section, plan = _planned_trim(image, ["frame"], [(u / 1024, v / 1024) for u, v in points])
    detail, grey = section.subsections
    assert detail.material == "dsf_trim_detail~frame"
    assert not plan.art_flat
    assert id(detail) in plan.atlas_subs
    assert plan.submaterial(section, detail).kind == "textured"
    assert plan.submaterial(section, grey).kind == "swatch"


def test_small_flat_charts_sample_triangles_not_bbox():
    # A split dsf_trim_grey or dsf_trim_gloss chart smaller than SWATCH_TEXELS must still
    # reach _art_swatch's triangle sampler instead of averaging contrasting neighbours in
    # its UV bounding rectangle (e.g. POR_045_GT3RSR_11 bumperFa/matte_colors).
    pts = [(200.2, 100.2), (202.8, 102.8), (202.7, 102.9), (502, 502), (518, 502), (502, 518)]
    uvs = [(u / 1024, v / 1024) for u, v in pts]
    cases = (
        ("frame", "dsf_trim_grey", 8, {}),
        ("plastic2", "dsf_trim_gloss", 24, {"plastic2": {"PaintScale": 1.0, "SpecularAmount": 4.0}}),
    )
    for technique, prefix, level, settings in cases:
        image = np.full((1024, 1024, 4), 255, np.uint8)
        image[..., :3] = 240
        # Thin diagonal strip (3 texels across, < SWATCH_TEXELS) inside a bright 3x3 bbox.
        for k in range(3):
            image[100 + k, 200 + k, :3] = level
        # Keep another large triangle so the source subsection starts as textured before split.
        image[500:520, 500:520, :3] = 120
        section, plan = _planned_trim(image, [technique], uvs, settings=settings)
        small = next(s for s in section.subsections if s.indices == [0, 1, 2])
        assert small.material.startswith(prefix), small.material
        subm = plan.submaterial(section, small)
        assert subm.kind == "swatch"
        assert subm.colour[:3] == (level, level, level), (technique, subm.colour)


def test_two_solid_charts_and_a_non_glossy_swatch():
    from pathlib import Path
    from unittest.mock import patch

    from dsfforza.convert import dsf_materials as dm

    # frame has no gloss. Two disconnected RGB565 colours on one textured
    # subsection must not get averaged together, even with the same output name.
    image = np.full((32, 32, 4), 255, np.uint8)
    image[:, :16, :3] = 73
    image[:, 16:, :3] = 177
    cache = fm.AtlasCache(Path())
    cache._cache[fm.NODAMAGE] = cache._cache[fm.LIGHTS] = (32, 32, bytearray(image.tobytes()))
    verts = []
    for j, u in enumerate((0.1, 0.6, 0.1)):
        for dx, dz in ((0, 0), (1, 0), (0, 1)):
            verts.append(carbin.Vertex((j + 0.5 * dx, 0, dz), (u + 0.2 * dx, 0.2 + 0.2 * dz), (0, 0), (0, 1, 0)))
    textured = carbin.SubSection("frame", 1, 4, (0, 1, 0, 1), list(range(6)))
    swatch = carbin.SubSection("frame", 1, 4, (0.75, 0, 0.5, 0), [6, 7, 8])
    section = carbin.Section("body", (0, 0, 0), (0, 0, 0), (1, 1, 1), verts, [], [textured, swatch])
    (out,), report = trim_art.split_trim_art([section], cache, settings={})
    assert report["body/frame"]["grey"] == 3
    assert [s.indices for s in out.subsections] == [[0, 1, 2], [3, 4, 5], [6, 7, 8]]
    with patch.object(fm, "AtlasCache", return_value=cache):
        plan = dm.Texturing(Path()).plan([out], {1})
    assert [plan.submaterial(out, sub).colour[0] for sub in out.subsections] == [73, 177, 177]


def test_chart_weld_respects_source_position_and_uv_codes():
    # Four copies of a corner. A normal or UV1 seam alone doesn't split body
    # artwork. A one-code delta in either UV0 or position does, even near zero.
    pool = []
    for i, (x, u) in enumerate(((0, 0), (0, 0), (0, 1 / 65535), (1 / 32767, 0))):
        pool.append(carbin.Vertex((x, 0, 0), (u, 0), (i / 4, 0), (0, 1 - i % 2, i % 2)))
        for z in (0, 1):
            pool.append(carbin.Vertex((i + 1, 0, z), (1, z), (0, 0), (0, 1, 0)))
    charts = trim_art.uv_charts(pool, np.arange(12).reshape(-1, 3))
    assert charts == [[0, 1], [2], [3]]
    # Two colours on the split normal form one picture. The two independent
    # flat charts must not inherit that picture's atlas allocation.
    rows = np.concatenate([_rows(1, (level,) * 3) for level in (24, 120, 24, 120)])
    classes = trim_art.classify_charts(charts, rows, np.arange(5), 1.0)
    assert classes == [(trim_art.ART, None)] * 2 + [None, (trim_art.GREY, trim_art.dxt_cell((120,) * 3))]


def test_a_picture_split_over_triangles_goes_whole():
    from dsfforza.formats import carbin

    # The F40's engine picture: one quad of four triangles round a centre vertex, two of them
    # on flat texels of the shared trim's colour and two with light bars; and a lone flat
    # triangle apart.
    corners = [(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1), (0.5, 0, 0.5), (3, 0, 0), (4, 0, 0), (3, 0, 1)]
    pool = [carbin.Vertex(p, (p[0] / 4, p[2]), (0.0, 0.0), (0.0, 1.0, 0.0)) for p in corners]
    tris = [[0, 1, 4], [1, 2, 4], [2, 3, 4], [3, 0, 4], [5, 6, 7]]
    bars = np.concatenate([_rows(30, (10, 10, 10)), _rows(10, (60, 60, 60))])
    rows = [_rows(40, (24, 24, 24)), bars, _rows(40, (24, 24, 24)), bars, _rows(40, (24, 24, 24))]
    every = np.concatenate(rows)
    offsets = np.arange(0, 41 * 5, 40)[:6]
    charts = trim_art.uv_charts(pool, tris)
    assert sorted(len(c) for c in charts) == [1, 4]
    classes = trim_art.classify_charts(charts, every, offsets, 1.0)
    assert classes == [(trim_art.DETAIL, None)] * 4 + [None]
    # A triangle on alpha-zero white contributes to the whole RGB-only chart.
    rows[0] = _rows(40, (250, 250, 250), alpha=0)
    classes = trim_art.classify_charts(charts, np.concatenate(rows), offsets, 1.0)
    assert classes == [(trim_art.ART, None)] * 4 + [None]


# --- seen_from_outside view-order equivalence --------------------------------------------


def _seen_reference(occluders, candidates):
    """The original: the views in _view_directions' order, each projected afresh."""
    if len(candidates) == 0:
        return np.zeros(0, bool)
    surface = np.concatenate(
        [trim_art._surface_points(occluders, trim_art.VIEW_PIXEL * 0.7), candidates.reshape(-1, 3)]
    )
    centroid = candidates.mean(1, keepdims=True)
    probes = np.concatenate([centroid, candidates + (centroid - candidates) * 0.25], axis=1)
    seen = np.zeros(len(candidates), bool)
    for d in trim_art._view_directions():
        d = np.array(d)
        up = np.array([0.0, 1.0, 0.0]) if abs(d[1]) < 0.99 else np.array([0.0, 0.0, 1.0])
        right = np.cross(up, d)
        right /= np.linalg.norm(right)
        up = np.cross(d, right)
        sx, sy, depth = surface @ right, surface @ up, surface @ d
        np.negative(depth, out=depth)
        x0, y0 = sx.min(), sy.min()
        w = int((sx.max() - x0) / trim_art.VIEW_PIXEL) + 1
        h = int((sy.max() - y0) / trim_art.VIEW_PIXEL) + 1
        sx -= x0
        sx /= trim_art.VIEW_PIXEL
        sy -= y0
        sy /= trim_art.VIEW_PIXEL
        flat = sy.astype(int)
        flat *= w
        flat += sx.astype(int)
        buffer = np.full(w * h, np.inf)
        np.minimum.at(buffer, flat, depth)
        buffer = buffer.reshape(h, w)
        holes = np.isinf(buffer)
        if holes.any():
            padded = np.pad(buffer, 1, constant_values=np.inf)
            near = padded[:h, :w].copy()
            for dy, dx in ((dy, dx) for dy in range(3) for dx in range(3) if dy or dx):
                np.minimum(near, padded[dy : dy + h, dx : dx + w], out=near)
            buffer[holes] = near[holes]
        todo = ~seen
        p = probes[todo].reshape(-1, 3)
        px = np.clip(((p @ right - x0) / trim_art.VIEW_PIXEL).astype(int), 0, w - 1)
        py = np.clip(((p @ up - y0) / trim_art.VIEW_PIXEL).astype(int), 0, h - 1)
        visible = -(p @ d) <= buffer[py, px] + trim_art.VIEW_SLACK
        seen[np.flatnonzero(todo)] = visible.reshape(-1, probes.shape[1]).any(1)
        if seen.all():
            break
    return seen


def _box_shell_scene(rng, n):
    shell = []
    for axis in range(3):
        for side in (-1.0, 1.0):
            u, v = [a for a in range(3) if a != axis]
            for i in range(n):
                for j in range(n):
                    q = np.zeros((4, 3))
                    q[:, axis] = side
                    q[:, u] = -1 + 2 * np.array([i, i + 1, i + 1, i]) / n
                    q[:, v] = -1 + 2 * np.array([j, j, j + 1, j + 1]) / n
                    shell += [q[[0, 1, 2]], q[[0, 2, 3]]]
    loose = rng.uniform(-1.4, 1.4, (3 * n, 1, 3)) + rng.normal(0, 0.03, (3 * n, 3, 3))
    return np.concatenate([np.array(shell), loose]) * (2.0, 0.7, 1.0), len(shell)


def test_seen_from_outside_matches_the_original():
    rng = np.random.default_rng(23)
    hidden = seen = 0
    for n in (1, 3, 6, 10, 16):
        tris, shell = _box_shell_scene(rng, n)
        for candidates in (tris[shell:], tris[rng.random(len(tris)) < 0.3]):
            got = trim_art.seen_from_outside(tris, candidates)
            want = _seen_reference(tris, candidates)
            assert np.array_equal(got, want), n
            seen += int(want.sum())
            hidden += int((~want).sum())
    assert seen > 50 and hidden > 20, (seen, hidden)
    assert trim_art.seen_from_outside(tris, np.zeros((0, 3, 3))).shape == (0,)


# --- batched triangles_cells / triangles_texels / texel_points equivalence ---------------


def _random_triangles(rng, n, width, height):
    kind = rng.integers(0, 8, n)
    a = rng.uniform(-0.2, 1.2, (n, 2)) * (width, height)
    size = np.where(kind[:, None] < 2, 0.3, np.where(kind[:, None] < 5, 4.0, 40.0))
    pts = a[:, None] + rng.normal(0, 1, (n, 3, 2)) * size[:, :, None]
    pts[kind == 5, 2] = pts[kind == 5, 0]
    pts[kind == 6] = np.round(pts[kind == 6])
    pts[kind == 7, :, 1] = pts[kind == 7, :1, 1] + 1e-13 * rng.normal(size=(int((kind == 7).sum()), 3))
    pts[rng.random(n) < 0.02, rng.integers(0, 3), 0] = np.nan
    pts[rng.random(n) < 0.01, 1, 1] = np.inf
    pts[rng.random(n) < 0.01] *= 1e17
    return pts


def test_triangles_cells_match_triangle_cells():
    rng = np.random.default_rng(11)
    for case in range(12):
        width, height = int(rng.choice([1, 7, 64, 512])), int(rng.choice([1, 9, 64, 256]))
        pts = _random_triangles(rng, int(rng.choice([0, 1, 3, 400, 3000])), width, height)
        chunk, one_by_one = trim_art.CELLS_CHUNK, trim_art.CELLS_ONE_BY_ONE
        try:
            if case == 3:
                trim_art.CELLS_CHUNK = 50
            trim_art.CELLS_ONE_BY_ONE = (256, 0, 10**9)[case % 3]
            rows, cols, offsets = trim_art.triangles_cells((height, width), pts)
        finally:
            trim_art.CELLS_CHUNK, trim_art.CELLS_ONE_BY_ONE = chunk, one_by_one
        assert len(offsets) == len(pts) + 1 and offsets[0] == 0
        for k, tri in enumerate(pts):
            want_y, want_x = trim_art.triangle_cells((height, width), [tuple(map(float, p)) for p in tri])
            got = slice(offsets[k], offsets[k + 1])
            assert np.array_equal(rows[got], want_y) and np.array_equal(cols[got], want_x), (case, k, tri)
        assert offsets[-1] == len(rows) == len(cols)


def test_triangles_texels_match_triangle_texels():
    rng = np.random.default_rng(5)
    image = rng.integers(0, 256, (32, 48, 6))
    pts = _random_triangles(rng, 500, 48, 32)
    every, offsets = trim_art.triangles_texels(image, pts)
    for k, tri in enumerate(pts):
        want = trim_art.triangle_texels(image, [tuple(map(float, p)) for p in tri])
        got = every[offsets[k] : offsets[k + 1]]
        assert got.dtype == want.dtype and np.array_equal(got, want)


def test_texel_points_as_per_vertex():
    rng = np.random.default_rng(2)
    pool = [
        carbin.Vertex((0.0, 0.0, 0.0), tuple(rng.uniform(-2, 2, 2)), (0.0, 0.0), (0.0, 1.0, 0.0)) for _ in range(50)
    ]
    tris = [tuple(int(i) for i in rng.integers(0, 50, 3)) for _ in range(80)]
    m = fm.SubMaterial("misc", fm.TRIM, fm.NODAMAGE, "textured", (0.25, 0.7, -0.1, 1.3), (0, 0, 1, 1))
    pts = trim_art.texel_points(m, pool, tris, 512, 256)
    for k, tri in enumerate(tris):
        want = [((u := m.uv(pool[i].uv0))[0] * 512, u[1] * 256) for i in tri]
        assert [tuple(p) for p in pts[k].tolist()] == want
    assert trim_art.texel_points(m, pool, [], 512, 256).shape == (0, 3, 2)
    assert not math.isnan(pts.sum())


def test_lod_triangles_per_pool():
    rng = np.random.default_rng(9)
    pool = [carbin.Vertex(tuple(rng.normal(size=3)), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)) for _ in range(30)]
    lod0 = [carbin.Vertex(tuple(rng.normal(size=3)), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)) for _ in range(30)]
    subs = [
        carbin.SubSection(name, lod, 4, (0, 1, 0, 1, 0, 1, 0, 1), [int(i) for i in rng.integers(0, 30, 3 * n)])
        for name, lod, n in (("misc", 1, 5), ("glass", 1, 4), ("frame", 1, 3), ("misc", 0, 2), ("misc", 3, 1))
    ]
    sections = [carbin.Section("body", (0, 0, 0), (0, 0, 0), (0, 0, 0), pool, lod0, subs)]
    got = trim_art.lod_triangles(sections, 1)
    want = np.concatenate(
        [np.array([[pool[i].position for i in t] for t in sub.triangles()]) for sub in (subs[0], subs[2])]
    )
    assert np.array_equal(got, want)
