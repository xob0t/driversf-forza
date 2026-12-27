"""Garage pictures: the numpy image helpers of gui_assets give what their per-pixel
loops gave, and car_render's rasteriser, camera and glass behave (synthetic scenes,
no game files).

uv run python -m tests garage
"""

from __future__ import annotations

import math
import random

import numpy as np

from dsfforza.game import car_render as cr
from dsfforza.game import gui_assets as g


def test_gui_files_use_the_same_vanilla_sources_as_the_build():
    import tempfile
    from pathlib import Path
    from unittest import mock

    from dsfforza.game import game_paths

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()  # Windows TEMP may use an 8.3 alias.
        game = root / "game"
        (game / "media").mkdir(parents=True)
        relative = "Install/gui.sp"
        live = game / relative
        repo = root / "vanilla"
        current, legacy = (game / name / relative for name in game_paths.BACKUPS)
        for path in (live, repo / relative, current, legacy):
            path.parent.mkdir(parents=True)
            path.touch()
        with (
            mock.patch.object(game_paths, "game_dir", return_value=game),
            mock.patch.object(game_paths, "REPO_VANILLA", repo),
        ):
            for expected in (repo / relative, current, legacy, live):
                assert g.vanilla_file(relative) == expected
                expected.unlink()


# --- gui_assets.Image: the original loops ------------------------------------------------


def _resize_reference(img: g.Image, width: int, height: int) -> g.Image:
    out = g.Image(width, height)
    sx, sy = img.w / width, img.h / height
    for y in range(height):
        fy0, fy1 = y * sy, (y + 1) * sy
        for x in range(width):
            fx0, fx1 = x * sx, (x + 1) * sx
            acc, total = [0.0, 0.0, 0.0, 0.0], 0.0
            for yy in range(int(fy0), min(img.h, int(math.ceil(fy1)))):
                wy = min(fy1, yy + 1) - max(fy0, yy)
                for xx in range(int(fx0), min(img.w, int(math.ceil(fx1)))):
                    wgt = wy * (min(fx1, xx + 1) - max(fx0, xx))
                    o = (yy * img.w + xx) * 4
                    a = img.px[o + 3] * wgt
                    acc[0] += img.px[o] * a
                    acc[1] += img.px[o + 1] * a
                    acc[2] += img.px[o + 2] * a
                    acc[3] += a
                    total += wgt
            o = (y * width + x) * 4
            if acc[3] > 0:
                out.px[o : o + 3] = bytes(min(255, int(c / acc[3] + 0.5)) for c in acc[:3])
            out.px[o + 3] = min(255, int(acc[3] / max(total, 1e-9) + 0.5))
    return out


def _paste_reference(img: g.Image, other: g.Image, left: int, top: int) -> None:
    for y in range(other.h):
        ty = top + y
        if not 0 <= ty < img.h:
            continue
        for x in range(other.w):
            tx = left + x
            if not 0 <= tx < img.w:
                continue
            o = (y * other.w + x) * 4
            a = other.px[o + 3] / 255
            if a <= 0:
                continue
            q = (ty * img.w + tx) * 4
            b = img.px[q + 3] / 255
            out_a = a + b * (1 - a)
            for c in range(3):
                img.px[q + c] = int((other.px[o + c] * a + img.px[q + c] * b * (1 - a)) / out_a + 0.5)
            img.px[q + 3] = int(out_a * 255 + 0.5)


def _random_image(rng: random.Random, w: int, h: int) -> g.Image:
    px = bytearray(rng.getrandbits(8) for _ in range(w * h * 4))
    for i in range(3, len(px), 4):  # some fully transparent and fully opaque pixels
        px[i] = rng.choice((0, 255, px[i]))
    return g.Image(w, h, px)


def test_image_resize_matches_the_loop():
    rng = random.Random(7)
    for (w, h), (ow, oh) in (((37, 23), (11, 9)), ((64, 40), (30, 17)), ((20, 12), (20, 12)), ((9, 31), (4, 13))):
        img = _random_image(rng, w, h)
        new, old = img.resize(ow, oh).array().astype(int), _resize_reference(img, ow, oh).array().astype(int)
        # The same sums in another order: at most one step where a value sits on .5.
        assert np.abs(new - old).max() <= 1
        assert (new != old).mean() < 0.01


def test_image_paste_matches_the_loop():
    rng = random.Random(8)
    for left, top in ((3, 2), (-4, -3), (10, 6), (30, 1)):
        base, top_img = _random_image(rng, 24, 16), _random_image(rng, 13, 11)
        want = g.Image(base.w, base.h, base.px)
        _paste_reference(want, top_img, left, top)
        base.paste(top_img, left, top)
        assert base.px == want.px


def test_image_bbox_crop_flip():
    rng = random.Random(9)
    img = g.Image(30, 20)
    img.array()[5:12, 7:19] = [1, 2, 3, 200]
    assert img.bbox(8) == (7, 5, 19, 12)
    assert img.bbox(8, (10, 0, 30, 20)) == (10, 5, 19, 12)
    assert g.Image(4, 4).bbox() is None
    img = _random_image(rng, 9, 5)
    flipped = img.flip_h()
    for y in range(5):
        for x in range(9):
            o, q = (y * 9 + x) * 4, (y * 9 + 8 - x) * 4
            assert flipped.px[q : q + 4] == img.px[o : o + 4]
    crop = img.crop(2, 1, 7, 4)
    assert (crop.w, crop.h) == (5, 3)
    assert crop.px[:4] == img.px[(1 * 9 + 2) * 4 : (1 * 9 + 2) * 4 + 4]


# --- car_render --------------------------------------------------------------------------


def test_fragments_are_the_covered_pixel_centres():
    rng = np.random.default_rng(3)
    width, height = 40, 30
    sx = rng.uniform(-5, 45, (60, 3))
    sy = rng.uniform(-5, 35, (60, 3))
    sx[:20] = sx[:20, :1] + rng.uniform(-3, 3, (20, 3))  # small triangles too
    sy[:20] = sy[:20, :1] + rng.uniform(-3, 3, (20, 3))
    sw = rng.uniform(0.1, 1.0, (60, 3))
    k, w, t = cr._fragments(sx, sy, sw, width, height)
    got = set(zip(k.tolist(), t.tolist()))
    want = set()
    for n in range(60):
        (ax, bx, cx), (ay, by, cy) = sx[n], sy[n]
        area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        if abs(area) <= 1e-12:
            continue
        for y in range(height):
            for x in range(width):
                px, py = x + 0.5, y + 0.5
                l0 = ((bx - px) * (cy - py) - (by - py) * (cx - px)) / area
                l1 = ((cx - px) * (ay - py) - (cy - py) * (ax - px)) / area
                if l0 >= -1e-9 and l1 >= -1e-9 and 1 - l0 - l1 >= -1e-9:
                    want.add((y * width + x, n))
    # Pixel centres exactly on an edge may go either way.
    assert len(got ^ want) <= 0.01 * len(want)
    _, tri = cr._nearest(k, w, t, width * height)
    for pixel in range(0, width * height, 7):
        here = t[k == pixel]
        if len(here):
            assert tri[pixel] == here[np.argmax(w[k == pixel])]
        else:
            assert tri[pixel] == -1


def test_nearest_uses_stored_precision_for_biased_winners_and_ties():
    # #320: the Carlton's interior copy of the nose beats the plate. Its biased
    # inverse depth is not exactly representable in the float32 buffer.
    biased = float(np.float32(0.2275)) * (1 - cr.INTERIOR_BIAS[1])
    stored = np.float32(biased)
    assert float(stored) != biased
    depth, tri = cr._nearest(
        np.array([0, 1, 1, 2, 2]),
        np.array([biased, 0.2178, biased, stored, biased]),
        np.array([3, 0, 3, 5, 3]),
        4,
    )
    np.testing.assert_array_equal(depth, [stored, stored, stored, -np.inf])
    np.testing.assert_array_equal(tri, [3, 3, 3, -1])


def _quad(x0, x1, y0, y1, z) -> np.ndarray:
    """Two triangles of an axis-aligned quad in the plane z = `z`."""
    a, b, c, d = (x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)
    return np.array([[a, b, c], [a, c, d]], np.float32)


def _scene(quads: list[tuple[np.ndarray, int]], materials: list[cr.Material]) -> cr.Scene:
    pos = np.concatenate([q for q, _ in quads])
    nrm = np.concatenate([cr._face_normals(q) for q, _ in quads])
    return cr.Scene(
        pos,
        nrm,
        np.zeros(pos.shape[:2] + (2,), np.float32),
        np.full(pos.shape[:2], 0.5, np.float32),
        np.concatenate([np.full(len(q), m, np.int32) for q, m in quads]),
        materials,
    )


def test_camera_front_right():
    """The camera stands on the car's front right (DSF: +z forward, +x the car's
    left), so the nose is drawn on the right and the right side faces the camera."""
    view = cr._View(
        _scene([(_quad(-1, 1, 0, 1.4, 2.3), 0)], [cr.Material("paint", None, np.ones(3))]), cr.VANILLA_CAMERA, 400, 200
    )
    nose = view.project(np.array([[0.0, 0.5, 2.3]]))
    tail = view.project(np.array([[0.0, 0.5, -2.3]]))
    right_side = view.project(np.array([[-1.0, 0.5, 0.0]]))
    left_side = view.project(np.array([[1.0, 0.5, 0.0]]))
    assert nose[0][0] > tail[0][0]
    assert right_side[2][0] < left_side[2][0]  # nearer
    top, bottom = view.project(np.array([[0.0, 1.4, 0.0]])), view.project(np.array([[0.0, 0.0, 0.0]]))
    assert top[1][0] < bottom[1][0]  # up is up


def test_tone_holdout_excludes_tuning_families():
    from tools.re import garage_tone_heldout as survey

    names = ["unlicensed_bus", "audi_q7", "unlicensed_van", "audi_s5", "ford_gt"]
    folds, holdout, unseen = survey.split(names)
    assert folds.tolist() == [2, 0, 2, 0, 1]
    assert holdout.tolist() == [True, False, True, True, True]
    assert unseen.tolist() == [True, False, True, False, True]


def test_tone_errors_use_identical_opaque_pixels_including_black():
    from tools.re import garage_tone_heldout as survey

    target = np.zeros((1, g.FIT_LEFT + 3, 4), np.uint8)
    target[..., 3] = 255
    bright = np.full_like(target, 255)
    partial = target.copy()
    partial[0, -1, 3] = 191
    bright[0, -1, :3] = 0
    rows = survey.errors(target, {"bright": bright, "partial": partial}, g.Image.from_array(target))
    assert rows["bright"][-1] == 2
    assert rows["bright"][0] == 1
    assert rows["bright"][1] == 5 / 8  # four V percentiles and white, identical saturation
    assert rows["partial"][:2] == [0, 0]


def test_shadow_profile_excludes_panel_and_clipped_samples():
    from tools.re import garage_tone_heldout as survey

    alpha = np.zeros((g.PANEL[3] + 4, 3), np.uint8)
    alpha[: g.PANEL[3]] = 255
    alpha[-4:, 0] = [250, 128, 0, 0]
    alpha[-4:, 1] = [255, 0, 255, 64]
    alpha[-4:, 2] = [191, 32, 0, 0]
    values = survey.profile(alpha)
    np.testing.assert_allclose(values[:, 0], [128 / 255, 0, 0])
    assert values[0, 1] == 64 / 255
    assert np.isnan(values[1:, 1]).all()
    assert np.isnan(values[:, 2]).all()


def test_shadow_control_ignores_the_entire_test_fold():
    from tools.re import garage_tone_heldout as survey

    profiles = np.array([[[1], [1]], [[0.8], [1]], [[0.2], [np.nan]]])
    predicted = survey.median_profiles(profiles, np.array([0, 0, 1]))
    np.testing.assert_allclose(predicted[:, :, 0], [[0.2, 0], [0.2, 0], [0.9, 1]])


def test_studio_sensitivity_excludes_tuning_and_paint_families_on_both_sides():
    from tools.re import garage_tone_heldout as survey

    names = ["audi_q7", "audi_s5", "shelby_cobra_427", "nissan_gt_r", "ford_gt", "ford_rs200", "fiat_500"]
    seen = []
    for (group, _), train, test in survey.study_splits(names):
        if group == "strict":
            assert set(train) | set(test) == {4, 5, 6}
            seen.extend(test)
        assert (4 in train) == (5 in train)
        assert set(train).isdisjoint(test)
    assert sorted(seen) == [4, 5, 6]


def test_grid_objective_matches_rgb_and_picture_tone():
    from tools.re import garage_tone_heldout as survey

    rgb = np.array([[0, 0, 0], [255, 255, 255], [80, 33, 10], [205, 200, 210]], np.uint8)
    target = 255 - rgb
    loss = survey.grid_loss(cr._srgb_to_linear(np.stack([target, rgb]) / 255) / cr.EXPOSURE, target)
    expected = np.abs(survey.tone(rgb) - survey.tone(target)).mean() + np.abs(rgb.astype(float) - target).mean() / 255
    np.testing.assert_allclose(loss, [0, expected], atol=1e-12)


def test_garage_shadow_composites_under_glass_without_moving_solids():
    rgba = np.zeros((40, 50, 4), np.uint8)
    rgba[5:25, 12:36] = [60, 120, 180, 255]
    rgba[25, 20] = [100, 140, 200, 128]
    original = rgba.copy()
    cr._garage_shadow(rgba, (-2, 6, 1, 94, 20))
    assert np.array_equal(original[5:25, 12:36], rgba[5:25, 12:36])
    assert rgba[27, 20].tolist() == [0, 0, 0, 94]
    alpha = 128 + 127 * 94 / 255
    assert rgba[25, 20, 3] == round(alpha)
    assert rgba[25, 20, :3].tolist() == [round(c * 128 / alpha) for c in (100, 140, 200)]
    assert not rgba[:5].any() and not rgba[:, -1].any()


def test_floor_grid_losses_match_direct_alpha_errors():
    from tools.re import garage_tone_heldout as survey

    coverage = np.array([0, 0, 1, 0.5, 0.75, 1, 1])
    target = np.array([0, 90, 255, 47, 45, 120, 85], float)
    expected = np.abs(coverage[:, None] * survey.PEAKS - target[:, None]).mean(axis=0)
    np.testing.assert_allclose(survey.peak_losses(coverage, target), expected)


def test_albedo_control_has_unit_exposure_and_no_lighting():
    from tools.re import garage_tone_heldout as survey

    paint = cr.Paint.flat((125, 30, 15))
    scene = _scene([(_quad(-1, 1, 0, 1, 0), 0)], [cr.Material("paint", None, np.zeros(3), paint=paint)])
    frame = cr.rasterize(scene, cr._View(scene, cr.Camera(0, 0, 3), 80, 40))
    rgba = survey.albedo(scene, frame)
    assert rgba[20, 40].tolist() == [125, 30, 15, 255]
    assert not rgba[0, 0].any()


def test_glass_shows_what_is_behind():
    """A glass pane half in front of a red panel: through the glass the panel shows,
    darker; beside it the glass alone is partly transparent; the panel alone is opaque."""
    paint = cr.Material("paint", None, np.array([0.8, 0.05, 0.05], np.float32))
    glass = cr.Material("glass", None, np.zeros(3, np.float32))
    # Seen from the front (yaw 0, pitch 0): z is towards the camera.
    scene = _scene([(_quad(-1, 1, 0, 1, 0.0), 0), (_quad(-0.2, 2, 0, 1, 0.5), 1)], [paint, glass])
    camera = cr.Camera(0.0, 0.0, 3.0)
    img = cr.render(scene, camera, 300, 200)
    view = cr._View(scene, camera, 300, 200)

    def pixel(x, y, z):
        sx, sy, _ = view.project(np.array([[x, y, z]]))
        return img[int(sy[0]), int(sx[0])].astype(int)

    panel, through, glass_only = pixel(-0.6, 0.5, 0.0), pixel(0.5, 0.5, 0.0), pixel(1.6, 0.5, 0.5)
    assert panel[3] == 255 and panel[0] > 3 * panel[1]
    assert through[3] == 255 and through[0] > 2 * through[1]  # the red shows through
    assert through[0] < panel[0]  # dimmed by the glass
    assert 60 < glass_only[3] < 240  # see-through


def test_interior_wins_in_front_of_body_with_and_without_glass():
    # The cabin covers the body, with a window over just its left half. Exercise
    # both the ordinary opaque pass and the alpha-tested NumPy pass.
    body = cr.Material("paint", None, np.ones(3))
    glass = cr.Material("glass", None, np.zeros(3))
    for alpha_test in (False, True):
        tex = np.ones((2, 2, 4), np.float32)
        cabin = cr.Material("interior", tex, np.ones(3), alpha_test=alpha_test)
        scene = _scene(
            [(_quad(-1, 1, 0, 1, 0), 0), (_quad(-1, 1, 0, 1, 0.5), 1), (_quad(-1, 0, 0, 1, 1), 2)],
            [body, cabin, glass],
        )
        scene.inside = scene.mat == 1
        view = cr._View(scene, cr.Camera(0, 0, 3), 80, 40)
        frame = cr.rasterize(scene, view)
        np.testing.assert_array_equal(frame.tri >= 0, np.isfinite(frame.depth))
        pixels = np.array([20 * view.width + 30, 20 * view.width + 50])
        np.testing.assert_array_equal(np.isin(pixels, frame.layers[0][0]), [True, False])
        assert np.all(scene.inside[frame.tri[pixels]])
        expected = np.float32(1 / (view.eye[2] - 0.5)) * (1 - np.array(cr.INTERIOR_BIAS))
        np.testing.assert_array_equal(frame.depth[pixels], expected.astype(np.float32))


def test_fit_camera_finds_the_camera():
    """fit_camera recovers the camera a silhouette was drawn with (a box car)."""
    quads = []
    for z in (-2.2, 2.2):
        quads.append(_quad(-0.9, 0.9, 0, 1.3, z))
    box = np.concatenate(quads)
    side = box[:, :, [2, 1, 0]].copy()  # the same quads turned to face +-x
    side[:, :, 0] *= 0.9 / 2.2
    side[:, :, 2] *= 2.2 / 0.9
    roof = box[:, :, [0, 2, 1]].copy()
    roof[:, :, 1] = np.where(roof[:, :, 1] > 0, 1.3, 0.0)
    roof[:, :, 2] *= 2.2 / 1.3
    cabin = _quad(-0.7, 0.7, 1.3, 1.8, 0.4)
    pos = np.concatenate([box, side, roof, cabin])
    scene = _scene([(pos, 0)], [cr.Material("paint", None, np.ones(3))])
    truth = cr.Camera(36.0, 12.0, 1.3)
    target = cr.coverage(scene, truth, 360, 240)

    def score(cov):
        return float((cov & target).sum() / max(1, (cov | target).sum()))

    best, cam = cr.fit_camera(scene, score)
    assert best > 0.97
    assert abs(cam.yaw - truth.yaw) <= 2 and abs(cam.pitch - truth.pitch) <= 2


def test_garage_pictures_use_one_blas_thread():
    """build() and its render processes run numpy's BLAS on one thread (issue #326)."""
    from threadpoolctl import threadpool_info

    from dsfforza.game import gui_assets as g

    def blas_threads():
        return {i["num_threads"] for i in threadpool_info() if i["user_api"] == "blas"}

    before = blas_threads()
    limits = g.one_blas_thread()
    try:
        assert blas_threads() == {1}
    finally:
        limits.restore_original_limits()
    assert blas_threads() == before
    g._start_render_process(False)  # a render process's initializer: limited for good
    try:
        assert blas_threads() == {1}
    finally:
        from threadpoolctl import threadpool_limits

        threadpool_limits(limits=max(before), user_api="blas")


def test_blur_disc_fades_in():
    """A wheel submodel whose vertices all carry semantic 9 byte 3 = 2 is the speed-blur
    disc, invisible at rest (#221); byte 3 = 1 is drawn."""
    import struct

    from dsfforza.formats import vehicle_mesh as vm

    def mesh(byte3: int):
        elements = [vm.VertexElement(0, 4, 1, 0, 0), vm.VertexElement(9, 4, 2, 0, 8)]
        data = b"".join(struct.pack("<4h", i, 0, 0, 2048) + bytes((0, 0, 0, byte3)) for i in range(3))
        m = vm.Mesh()
        m.vertex_buffers[b"vb"] = vm.VertexBuffer(b"vb", 3, 12, elements, data)
        m.index_buffers[b"ib"] = struct.pack("<3H", 0, 1, 2)
        sub = vm.SubModel(b"s", b"m", b"vb", 0, b"ib", 0, 3)
        return m, sub

    assert cr._fades_in(*mesh(2), {})
    assert not cr._fades_in(*mesh(1), {})
    assert not cr._fades_in(*mesh(0), {})


def test_garage_picture_shows_sequence_1():
    """The garage picture draws palette entry 0, Forza's Sequence 1 (a Ferrari's red, not its
    brighter yellow, #402), even when it is black; pick_colours keeps it first on long lists."""
    from types import SimpleNamespace
    from unittest import mock

    from dsfforza.convert import paint

    def colours(*swatches):
        return [paint.ForzaColour(k + 1, rgb, False, "") for k, rgb in enumerate(swatches)]

    def drawn(*swatches):
        entries = [paint.shade(c) for c in colours(*swatches)]
        spss = SimpleNamespace(children=list(range(len(entries))))
        with (
            mock.patch.object(paint, "palette_set", return_value=spss),
            mock.patch.object(paint, "spsp_params", side_effect=lambda _stream, k: entries[k]),
        ):
            return cr.paint_colour(None, None).c2, entries[0]["g_vec3TintColour2"][:3]

    red, giallo, black = (192, 0, 0), (254, 215, 50), (5, 5, 5)
    for swatches in ((red, giallo, (220, 231, 237)), (black, giallo, red)):
        got, want = drawn(*swatches)
        assert np.allclose(got, want)
    many = colours(*[(k * 12, 255 - k * 12, (k * 37) % 256) for k in range(20)])
    assert paint.pick_colours(many)[0].sequence == 1


# --- the picture's badge and plate (gui-assets.md, "Picture layout") ----------------------


def test_picture_fit_uses_ink_and_the_solid_outline():
    # Tall body and a low, wide nose. A badge can sit above the nose.
    solid = np.ones((100, 200), bool)
    solid[:50, :50] = False
    ink = np.zeros((256, 512), bool)
    ink[80, 110] = True
    frame = ((210, 0), (500, 0), (240, 0))
    box = (0, 0, 200, 100)
    assert g._picture_fit(solid, box, ink, frame) == (420, 210, 80, 30)
    # A single plate pixel at the same x must clear even a partially
    # covered destination pixel when the silhouette is resampled.
    ink[171, 110] = True
    assert g._picture_fit(solid, box, ink, frame) == (389, 194, 111, 46)


def test_picture_frame_respects_card_and_glyphs_with_shadow():
    for w, h in ((140, 170), (700, 300), (440, 240)):
        car = g.Image(w + 100, h + 100, fill=(0, 0, 0, 100))
        car.solid = (15, 0, w + 15, h)
        car.array()[:h, 15 : w + 15] = (255, 0, 0, 255)
        badge = g.Image(98, 56, fill=(0, 255, 0, 128))
        plate = g.Image(98, 30, fill=(0, 255, 0, 128))
        plate.kind = "plate"
        pic = g.compose_picture(car, badge, plate, g.Image(*g.PICTURE_SIZE))
        red, green = pic.array()[..., 0], pic.array()[..., 1]
        assert not ((red > 0) & (green > 0)).any()
        x, y, r, b = g._mask_box(red > 0)
        assert 0 < x < r < pic.w and 0 < y < b < pic.h
        assert abs((r - x) - (b - y) * w / h) <= 3  # rounding at both ends


def test_shadow_overflow_preserves_body_and_includes_far_edge():
    image = g.Image(100, 80, fill=(255, 0, 0, 255))
    image.array()[60:] = (0, 0, 0, 100)
    image.array()[:, 80:] = (0, 0, 0, 100)
    image.array()[-1, -1] = (0, 255, 0, 100)
    fitted = g._fit_shadow(image, 422, 186, 80, 60)
    assert (fitted.w, fitted.h) == (90, 70)
    assert np.array_equal(fitted.array()[:60, :80], image.array()[:60, :80])
    assert fitted.array()[-1, -1, 1] > 0


def test_picture_places_badge_and_plate_glyphs_in_their_cells():
    """compose_picture draws the badge and plate glyphs at 1:1, each where its cell
    (BADGE_CELL, PLATE_CELL) and the cell offsets put it: a new glyph as add_glyphs places
    it, a vanilla one by its record's offsets."""
    w, h = g.PICTURE_SIZE
    backdrop = g.Image(w, h, fill=(0, 0, 0, 255))
    car = g.Image(40, 20, fill=(0, 0, 255, 255))
    badge = g.Image(60, 40, fill=(255, 0, 0, 255))
    badge.kind = "badge"
    plate = g.Image(90, 20, fill=(0, 255, 0, 255))
    plate.kind = "plate"
    pic = g.compose_picture(car, badge, plate, backdrop)
    red = pic.array()[..., 0] == 255
    green = (pic.array()[..., 1] == 255) & ~red
    bx, by = g.BADGE_CELL
    ys, xs = np.nonzero(red)
    assert (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1) == (
        bx + (g.CELL - 60) // 2,
        by + g.CELL - 40,
        bx + (g.CELL - 60) // 2 + 60,
        by + g.CELL,
    )
    ys, xs = np.nonzero(green)
    px, py = g.PLATE_CELL
    assert (xs.min(), ys.min()) == (px + (g.CELL - 90) // 2, py + g.PLATE_CENTRE_Y - 10)
    # A vanilla glyph keeps its own offsets.
    sheet = g.Image(100, 50, fill=(255, 0, 0, 255))
    vg = g.vanilla_glyph(sheet, {7: [7, 10, 5, 30, 20, 3, 70, 99, 99, 0]}, 7, "badge")
    assert (vg.w, vg.h, vg.cell, vg.kind) == (30, 20, (3, 70), "badge")
    assert g.vanilla_glyph(sheet, {}, 7, "badge") is None
    pic = g.compose_picture(car, vg, None, backdrop)
    ys, xs = np.nonzero(pic.array()[..., 0] == 255)
    assert (xs.min(), ys.min()) == (bx + 3, by + 70)
    # Oversized glyphs (> CELL - 1) are fitted to CELL - 1 and re-centred identically by _glyph_layer.
    wide_sheet = g.Image(110, 50, fill=(255, 0, 0, 255))
    big = g.vanilla_glyph(wide_sheet, {8: [8, 0, 0, 100, 20, 0, 70, 99, 99, 0]}, 8, "badge")
    layer = g._glyph_layer(big, None)
    lys, lxs = np.nonzero(layer.array()[..., 3] > 0)
    assert int(lxs.max() - lxs.min() + 1) == g.CELL - 1
    assert int(lys.max() + 1) == by + g.CELL
    pic_big = g.compose_picture(car, big, None, backdrop)
    np.testing.assert_array_equal(pic_big.array()[..., 0] == 255, layer.array()[..., 3] > 0)


def test_compose_picture_handles_degenerate_solid_and_extreme_aspects():
    """Zero-area .solid boxes and extreme synthetic 1x300 / 300x1 car images do not crash."""
    backdrop = g.Image(*g.PICTURE_SIZE, fill=(0, 0, 0, 255))
    zero_solid = g.Image(40, 20, fill=(0, 0, 255, 255))
    zero_solid.solid = (10, 10, 10, 10)
    out = g.compose_picture(zero_solid, None, None, backdrop)
    assert (out.w, out.h) == g.PICTURE_SIZE
    for dims in ((1, 300), (300, 1)):
        extreme = g.Image(*dims, fill=(0, 0, 255, 255))
        out = g.compose_picture(extreme, None, None, backdrop)
        assert (out.w, out.h) == g.PICTURE_SIZE


def test_badge_box_fills_the_cell_width():
    """A wide logo fills the cell's width (as vanilla's wide badges do), a square one
    BADGE_BOX's height."""
    wide = g.badge_glyph(g.Image(300, 100, fill=(9, 9, 9, 255)))
    assert (wide.w, wide.h) == (g.CELL - 1, round(100 * (g.CELL - 1) / 300))
    square = g.badge_glyph(g.Image(100, 100, fill=(9, 9, 9, 255)))
    assert (square.w, square.h) == (g.BADGE_BOX[1], g.BADGE_BOX[1])


def _preview_reference(picture) -> bytearray:
    """The original per-pixel checkerboard blend."""
    flat = bytearray(picture.px)
    for i in range(picture.w * picture.h):
        a = flat[i * 4 + 3] / 255
        bg = 90 if ((i % picture.w) // 16 + (i // picture.w) // 16) % 2 else 140
        for c in range(3):
            flat[i * 4 + c] = int(flat[i * 4 + c] * a + bg * (1 - a))
        flat[i * 4 + 3] = 255
    return flat


def test_preview_matches_the_pixel_loop():
    rng = np.random.default_rng(2)
    for w, h in ((64, 40), (37, 19)):
        rgba = rng.integers(0, 256, (h, w, 4), dtype=np.uint8)
        rgba[..., 3][rng.random((h, w)) < 0.3] = 255
        rgba[..., 3][rng.random((h, w)) < 0.3] = 0
        picture = g.Image.from_array(rgba)
        assert g.preview_rgba(picture) == _preview_reference(picture)


def test_plate_coverage_tiles_match_row_by_row():
    """Tiles of other sizes (one row, one column) count what the default tiles count."""
    for text, height in (("MURCIELAGO LP640", 76), ("#77 X", 30), ("Q", 40)):
        key = text.upper().translate(g.TEXT_FOLD)
        expected = g._text_plate(key, height, 0.22).px
        saved = g.PLATE_TILE
        try:
            for tile in ((1, 24), (3, 1), (16, 64)):
                g.PLATE_TILE = tile
                assert g._text_plate(key, height, 0.22).px == expected, (text, tile)
        finally:
            g.PLATE_TILE = saved


# --- backdrop recovery (issue #552; gui-assets.md, "Backdrop recovery") -------------------


def test_dilate_rect_asymmetric():
    """_dilate_rect(mask, (left, top, right, bottom)) marks [y-top..y+bottom, x-left..x+right]."""
    mask = np.zeros((20, 25), bool)
    mask[8, 10] = True
    mask[0, 0] = True  # clipped at border
    pad = (3, 1, 2, 4)
    got = g._dilate_rect(mask, pad)
    want = np.zeros_like(mask)
    want[8 - 1 : 8 + 4 + 1, 10 - 3 : 10 + 2 + 1] = True
    want[0 : 4 + 1, 0 : 2 + 1] = True
    np.testing.assert_array_equal(got, want)


def test_harmonic_fill_preserves_known_and_bridges_2d_harmonic_field():
    """_harmonic_fill leaves known pixels untouched and converges on a non-linear 2D harmonic
    field where 1D horizontal interpolation is wrong inside the hole."""
    h, w = 24, 32
    yy, xx = np.indices((h, w))
    # Discrete Laplacian of (x-16)^2 - (y-12)^2 is 2 - 2 = 0 everywhere, while row-wise
    # linear interpolation across x in [8..24) has a peak error of 0.15 * 8^2 = 9.6 levels.
    field = np.stack(
        [
            128 + 2 * (xx - 16) + 0.15 * ((xx - 16) ** 2 - (yy - 12) ** 2),
            120 + 3 * (yy - 12) - 0.12 * ((xx - 16) ** 2 - (yy - 12) ** 2),
            90 + (xx - 16) + (yy - 12),
        ],
        axis=-1,
    )
    ref = np.clip(np.round(field), 0, 255).astype(np.uint8)
    known = np.ones((h, w), bool)
    known[6:18, 8:24] = False
    # Confirm 1D horizontal interpolation alone would fail by > 8 levels in the hole.
    xs = np.arange(w)
    row12_1d = np.interp(xs[8:24], xs[known[12]], ref[12, known[12], 0])
    assert float(np.abs(row12_1d - ref[12, 8:24, 0]).max()) > 8.0

    corrupted = ref.copy()
    corrupted[~known] = (255, 0, 255)
    filled = g._harmonic_fill(corrupted, known)
    np.testing.assert_array_equal(filled[known], ref[known])
    assert int(np.abs(filled.astype(int) - ref.astype(int)).max()) <= 1


def test_recover_backdrop_from_masks_explicit_unknown_and_observations():
    """recover_backdrop_from_masks preserves every cov >= 1 observation (including cov == 1 and 2),
    rejects a single outlier at cov == 3, leaves cov == 0 explicitly transparent by default, and
    only fills cov == 0 when fill_unknown=True."""
    h, w = 28, 36
    panel = (1, 1, 33, 25)
    yy, xx = np.indices((h, w))
    true_bg = np.stack([30 + 3 * xx, 50 + 4 * yy, 20 + xx + yy], axis=-1).astype(np.uint8)
    n = 8
    pics = np.zeros((n, h, w, 4), np.uint8)
    pics[:, panel[1] : panel[3], panel[0] : panel[2], :3] = true_bg[panel[1] : panel[3], panel[0] : panel[2]]
    pics[:, panel[1] : panel[3], panel[0] : panel[2], 3] = 255
    masks = np.zeros((n, h, w), bool)
    for i in range(n):
        # Always covered: cov == 0
        masks[i, 12:18, 18:26] = True
        pics[i, 12:18, 18:26, :3] = (200, 10 + i * 20, 15)
        # Covered in 7 of 8 pictures -> cov == 1
        if i < 7:
            masks[i, 18:22, 3:8] = True
            pics[i, 18:22, 3:8, :3] = (255, 0, 0)
        # Covered in 6 of 8 pictures -> cov == 2
        if i < 6:
            masks[i, 12:16, 3:8] = True
            pics[i, 12:16, 3:8, :3] = (0, 255, 0)
        # Covered in 5 of 8 pictures -> cov == 3
        if i < 5:
            masks[i, 4:8, 3:9] = True
            pics[i, 4:8, 3:9, :3] = (255, 255, 255)
    # Inject a single unmasked outlier on picture 7 inside [4:8, 3:9] (where cov = 3): median rejects it.
    pics[7, 4:8, 3:9, :3] = (250, 0, 0)

    backdrop, cov = g.recover_backdrop_from_masks(pics, masks, panel)
    rgba = backdrop.array()
    # Outside panel: transparent and coverage 0
    assert (rgba[0, :, 3] == 0).all() and (rgba[:, 0, 3] == 0).all()
    assert (cov[0, :] == 0).all() and (cov[:, 0] == 0).all()
    # Always-covered interior: coverage == 0, explicitly unknown (alpha == 0, RGB == 0)
    assert (cov[12:18, 18:26] == 0).all()
    assert (rgba[12:18, 18:26] == 0).all()
    # Single- and two-observation regions: cov == 1 and cov == 2 preserved with exact observed RGB
    assert (cov[18:22, 3:8] == 1).all()
    assert (rgba[18:22, 3:8, 3] == 255).all()
    np.testing.assert_array_equal(rgba[18:22, 3:8, :3], true_bg[18:22, 3:8])
    assert (cov[12:16, 3:8] == 2).all()
    assert (rgba[12:16, 3:8, 3] == 255).all()
    np.testing.assert_array_equal(rgba[12:16, 3:8, :3], true_bg[12:16, 3:8])
    # Left glyph band: exact coverage 3, exact true backdrop recovered despite 1 unmasked red outlier
    assert (cov[4:8, 3:9] == 3).all()
    np.testing.assert_array_equal(rgba[4:8, 3:9, :3], true_bg[4:8, 3:9])
    # Fully unmasked pixels: coverage == n and exact true backdrop
    assert int(cov[2, 2]) == n
    np.testing.assert_array_equal(rgba[2, 2, :3], true_bg[2, 2])

    # Compositor mode (fill_unknown=True) fills only cov == 0 with opaque harmonic continuation.
    filled, cov2 = g.recover_backdrop_from_masks(pics, masks, panel, fill_unknown=True)
    frgba = filled.array()
    np.testing.assert_array_equal(cov2, cov)
    assert (frgba[12:18, 18:26, 3] == 255).all()
    assert int(frgba[12:18, 18:26, 0].max()) < 160
    np.testing.assert_array_equal(frgba[cov >= 1], rgba[cov >= 1])


def test_vanilla_backdrop_cache_rejects_missing_gui_and_all_failed_fits():
    """vanilla_backdrop_with_coverage validates gui existence before reading cache, reports missing
    vehiclestats.lua cleanly, and aborts instead of caching when every silhouette fit fails."""
    import json
    import tempfile
    from pathlib import Path
    from unittest import mock

    w, h = g.PICTURE_SIZE
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        cdir = tmp_path / "cache"
        cdir.mkdir()
        (cdir / g.BACKDROP_CACHE).write_bytes(bytes(w * h * 4))
        (cdir / g.BACKDROP_COV_CACHE).write_bytes(bytes(w * h))
        (cdir / g.BACKDROP_META_CACHE).write_text(json.dumps({"gui": "stale"}), encoding="utf-8")

        # Nonexistent --gui must fail rather than returning a stale cache.
        try:
            g.vanilla_backdrop_with_coverage(tmp_path / "missing.sp", cache_dir=cdir)
        except FileNotFoundError:
            pass
        else:
            raise AssertionError("expected FileNotFoundError for missing gui.sp")

        fake_gui = tmp_path / "gui.sp"
        fake_gui.write_bytes(b"fake")
        fake_sp = tmp_path / "dngvehicles.sp"
        fake_sp.write_bytes(b"fake")
        fake_fonts = tmp_path / "Fonts.fchunk"
        fake_fonts.write_bytes(b"fake")
        fake_lua = tmp_path / "vehiclestats.lua"
        fake_lua.write_text("-- stats", encoding="utf-8")

        # Save a valid cache entry, then verify parameter changes, missing Lua, or mixed-generation
        # payloads all invalidate it.
        with mock.patch.object(g, "VEHICLE_STATS_LUA", fake_lua):
            meta = g._backdrop_cache_meta(fake_gui, fake_sp, fake_fonts)
            img0 = g.Image(w, h, bytes([42] * (w * h * 4)))
            cov0 = np.ones((h, w), np.uint8)
            g._save_backdrop_cache(cdir, img0, cov0, meta)
            assert g._load_backdrop_cache(cdir, meta) is not None
            # Changing recovery constants invalidates cache metadata.
            with mock.patch.object(cr, "GARAGE_SHADOW", (-1, 1, 1, 50, 200)):
                assert g._load_backdrop_cache(cdir, g._backdrop_cache_meta(fake_gui, fake_sp, fake_fonts)) is None
            with mock.patch.object(g.backdrop, "DXT5_BLOCK", 8):
                assert g._load_backdrop_cache(cdir, g._backdrop_cache_meta(fake_gui, fake_sp, fake_fonts)) is None
            with mock.patch.object(g.backdrop, "BACKDROP_FIT_RECALL", 0.5):
                assert g._load_backdrop_cache(cdir, g._backdrop_cache_meta(fake_gui, fake_sp, fake_fonts)) is None
            # Mutating payload without updating metadata (mixed generation) fails SHA-256 check.
            (cdir / g.BACKDROP_COV_CACHE).write_bytes(bytes(w * h))
            assert g._load_backdrop_cache(cdir, meta) is None

        # Missing vehiclestats.lua raises FileNotFoundError even when a cache exists.
        with (
            mock.patch.object(g.game_paths, "vanilla", return_value=fake_sp),
            mock.patch.object(g, "VEHICLE_STATS_LUA", tmp_path / "nope.lua"),
            mock.patch.object(g.backdrop, "vanilla_file", return_value=fake_fonts),
        ):
            try:
                g.vanilla_backdrop_with_coverage(fake_gui, cache_dir=cdir, jobs=1)
            except FileNotFoundError as exc:
                assert "game_data prepare" in str(exc)
            else:
                raise AssertionError("expected FileNotFoundError when vehiclestats.lua is missing")

        # All rejected fits raise RuntimeError and do not overwrite the cache with contaminated data.
        cdir2 = tmp_path / "cache2"
        dummy_pic = np.full((h, w, 4), 128, np.uint8)
        with (
            mock.patch.object(g.game_paths, "vanilla", return_value=fake_sp),
            mock.patch.object(g, "VEHICLE_STATS_LUA", fake_lua),
            mock.patch.object(g.backdrop, "vanilla_file", return_value=fake_fonts),
            mock.patch.object(g.backdrop, "_vanilla_picture_records", return_value=[("car_a", b"", dummy_pic)] * 3),
            mock.patch.object(g.backdrop, "vanilla_stats", dict),
            mock.patch.object(
                g.backdrop,
                "_multi_maker_dxt5_ref",
                return_value=(np.zeros((h, w, 3), np.int16), np.zeros((h, w), bool)),
            ),
            mock.patch.object(g.backdrop, "_vanilla_glyph_masks", return_value=(np.zeros((3, h, w), bool), 0, 0)),
            mock.patch.object(g.backdrop, "_fit_backdrop_car", return_value=(np.zeros((h, w), bool), 0.2)),
        ):
            try:
                g.vanilla_backdrop_with_coverage(fake_gui, cache_dir=cdir2, jobs=1)
            except RuntimeError as exc:
                assert "recall" in str(exc)
            else:
                raise AssertionError("expected RuntimeError when all fits fail recall")
        assert not (cdir2 / g.BACKDROP_CACHE).exists()


def test_match_one_glyph_locates_and_masks_shifted_glyph():
    """_match_one_glyph locates a glyph shifted from its nominal cell and masks only alpha > 0 pixels."""
    rng = np.random.default_rng(11)
    pic = rng.integers(0, 256, (256, 512, 4), dtype=np.uint8)
    sheet = np.zeros((40, 40, 4), dtype=np.uint8)
    glyph = rng.integers(0, 256, (12, 16, 4), dtype=np.uint8)
    glyph[..., 3] = 255
    glyph[0:3, 0:3, 3] = 0  # transparent corner stays unmasked
    sheet[5:17, 4:20] = glyph
    records = {77: [77, 4, 5, 16, 12, 10, 20, 99, 99, 0]}
    # Place shifted (+3, -4) from nominal BADGE_CELL + offsets = (30, 71) -> (33, 67)
    tx, ty = 33, 67
    on = glyph[..., 3] > 0
    pic[ty : ty + 12, tx : tx + 16, :3][on] = glyph[..., :3][on]
    ok, mask = g._match_one_glyph(pic, records, sheet, 77, g.BADGE_CELL)
    assert ok and mask is not None
    want = np.zeros((256, 512), bool)
    want[ty : ty + 12, tx : tx + 16] = on
    np.testing.assert_array_equal(mask, want)
    # Missing code returns (False, None)
    assert g._match_one_glyph(pic, records, sheet, 99, g.BADGE_CELL) == (False, None)


def test_backdrop_has_no_synthetic_fog_or_text_blend_constants():
    """Issue #552: synthetic fog/text-blend and heuristic pad/fallback constants are removed;
    PANEL matches vanilla alpha."""
    for removed in (
        "FOG_FROM",
        "FOG_BLEND",
        "BACKDROP_TEXT_AREA",
        "BACKDROP_SHADOW_PAD",
        "BACKDROP_GLYPH_PAD",
        "BACKDROP_BADGE_FALLBACK",
        "BACKDROP_PLATE_FALLBACK",
    ):
        assert not hasattr(g, removed), removed
    assert g.PANEL == (1, 1, 470, 200)


def test_backdrop_derived_dxt5_greyscale_shadow_and_glyph_helpers():
    """Issue #552: DXT5 4x4 block snap, exact RGB565 greyscale invariant, GARAGE_SHADOW pad,
    and dynamic matched glyph cell-origin union behave deterministically."""
    # 1. _snap_dxt5_blocks snaps any touched pixel to its full aligned 4x4 block.
    m = np.zeros((12, 16), bool)
    m[5, 9] = True  # block (1, 2) -> rows 4..8, cols 8..12
    snapped = g._snap_dxt5_blocks(m)
    want = np.zeros((12, 16), bool)
    want[4:8, 8:12] = True
    np.testing.assert_array_equal(snapped, want)

    # 2. _is_greyscale_rgb565 accepts all 256 RGB565-quantized grey levels and rejects colour leaks.
    v = np.arange(256)
    r5 = np.round(v * 31 / 255).astype(int)
    g6 = np.round(v * 63 / 255).astype(int)
    r8 = ((r5 << 3) | (r5 >> 2)).astype(np.uint8)
    g8 = ((g6 << 2) | (g6 >> 4)).astype(np.uint8)
    grey_line = np.stack([r8, g8, r8], axis=-1)[None, :, :]
    assert g._is_greyscale_rgb565(grey_line).all()
    samples = np.array([[[120, 22, 24], [80, 80, 88], [80, 89, 80], [80, 88, 80]]], dtype=np.uint8)
    np.testing.assert_array_equal(g._is_greyscale_rgb565(samples), [[False, False, False, True]])

    # 3. _backdrop_shadow_pad derives left/bottom support from GARAGE_SHADOW and keeps top/right tight.
    left, top, right, bottom = g._backdrop_shadow_pad(int(cr.GARAGE_SHADOW[4]))
    assert left == 13 and bottom == 16 and top == 2 and right == 2
    s_left, _, _, s_bottom = g._backdrop_shadow_pad(int(cr.GARAGE_SHADOW[4]) // 2)
    assert s_left < left and s_bottom < bottom

    # 4. _glyph_cell_fallback aligns the union of matched CELL x CELL origins to DXT5 blocks inside PANEL.
    fb = g._glyph_cell_fallback([(18, 42), (25, 50)], g.BADGE_CELL, (256, 512))
    assert fb[40:152, 16:124].all()
    assert not fb[:40].any() and not fb[:, :16].any()
    fb_default = g._glyph_cell_fallback([], g.BADGE_CELL, (256, 512))
    assert fb_default[52:148, 20:116].all()


def test_render_car_loads_exterior_without_kind_1_interior():
    """render_car must pass interior=False to car_render.load_scene so kind-1 host interiors
    never composite over kind-2 clean exteriors (CLI builds and Web Builder alike)."""
    from pathlib import Path
    from unittest import mock

    fake_rgba = np.zeros((16, 20, 4), dtype=np.uint8)
    fake_rgba[4:12, 5:15] = (180, 20, 20, 255)
    fake_rgba[12:14, 4:14] = (0, 0, 0, 80)  # drop shadow

    for archive in (Path("merged.sp"), (Path("vanilla.sp"), Path("car.chnk"))):
        with (
            mock.patch.object(cr, "load_scene", return_value="scene") as load_mock,
            mock.patch.object(cr, "render", return_value=fake_rgba) as render_mock,
        ):
            out = g.render_car(archive, 709, size=(20, 16))
        load_mock.assert_called_once_with(archive, 709, interior=False)
        render_mock.assert_called_once_with("scene", cr.VANILLA_CAMERA, 20, 16)
        assert (out.w, out.h) == (11, 10)
        assert out.solid == (1, 0, 11, 8)


def test_filled_backdrop_cache_reuses_and_invalidates():
    """vanilla_backdrop_with_coverage(..., fill_unknown=True) caches the compositor-filled
    backdrop beside backdrop-v3.rgba and invalidates whenever backdrop-v3.rgba or .cov changes."""
    import tempfile
    from pathlib import Path
    from unittest import mock

    w, h = g.PICTURE_SIZE
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        cdir = tmp_path / "gui"
        fake_gui = tmp_path / "gui.sp"
        fake_sp = tmp_path / "dngvehicles.sp"
        fake_fonts = tmp_path / "Fonts.fchunk"
        fake_lua = tmp_path / "vehiclestats.lua"
        for p in (fake_gui, fake_sp, fake_fonts, fake_lua):
            p.write_bytes(b"stub")

        rgba = np.zeros((h, w, 4), np.uint8)
        rgba[1:200, 1:470] = (120, 130, 140, 255)
        rgba[50:60, 100:110] = (0, 0, 0, 0)
        cov = np.ones((h, w), np.uint8)
        cov[50:60, 100:110] = 0
        img0 = g.Image.from_array(rgba)

        with (
            mock.patch.object(g.game_paths, "vanilla", return_value=fake_sp),
            mock.patch.object(g, "VEHICLE_STATS_LUA", fake_lua),
            mock.patch.object(g.backdrop, "vanilla_file", return_value=fake_fonts),
        ):
            meta = g._backdrop_cache_meta(fake_gui, fake_sp, fake_fonts)
            g._save_backdrop_cache(cdir, img0, cov, meta)
            with mock.patch.object(g.backdrop, "_apply_compositor_fill", wraps=g._apply_compositor_fill) as fill_spy:
                filled1, _ = g.vanilla_backdrop_with_coverage(fake_gui, cache_dir=cdir, jobs=1, fill_unknown=True)
                filled2, _ = g.vanilla_backdrop_with_coverage(fake_gui, cache_dir=cdir, jobs=1, fill_unknown=True)
            assert fill_spy.call_count == 1
            assert filled1.px == filled2.px
            assert (cdir / g.BACKDROP_FILLED_CACHE).is_file()

            # Mutating the underlying backdrop invalidates the filled cache.
            rgba2 = rgba.copy()
            rgba2[10, 10, :3] = (200, 100, 50)
            g._save_backdrop_cache(cdir, g.Image.from_array(rgba2), cov, meta)
            with mock.patch.object(g.backdrop, "_apply_compositor_fill", wraps=g._apply_compositor_fill) as fill_spy2:
                filled3, _ = g.vanilla_backdrop_with_coverage(fake_gui, cache_dir=cdir, jobs=1, fill_unknown=True)
            assert fill_spy2.call_count == 1
            assert tuple(filled3.array()[10, 10, :3]) == (200, 100, 50)


# --- studio light, tone & decodable paint/chrome rules (issue #550) -----------------------


def test_default_paint_and_picture_paint_match_gpch26():
    """Issue #550: DEFAULT_PAINT comes from SSIC GLOBAL_Chassis(_LOD1) MACO defaults and
    picture_paint passes through GPCH 26 Fresnel power/bias unchanged."""
    for removed in ("DEFAULT_PAINT_SRGB", "LOW_POWER_FLOOR", "LOW_POWER_BIAS"):
        assert not hasattr(cr, removed), removed
    assert cr.Paint((0.8, 0.0, 0.0), (0.0, 0.0, 0.0), sheen=1.0, sheen_power=3.0) == cr.DEFAULT_PAINT
    low = cr.picture_paint((0.5, 0.5, 0.5), (0.05, 0.05, 0.05), 0.098, 0.25, True, reflection=0.7)
    assert (low.power, low.bias, low.metallic, low.reflection) == (0.098, 0.25, True, 0.7)


def test_garage_studio_display_preserves_day_and_applies_warm_contrast():
    """Issue #550: GARAGE_STUDIO applies warm linear balance and contrast power while
    leaving DAY (render_compare) bit-for-bit identical."""
    sample = np.array([[0.25, 0.25, 0.25], [0.6, 0.1, 0.05]], np.float32)
    np.testing.assert_allclose(cr.display(sample, cr.DAY), np.clip(sample * cr.EXPOSURE, 0.0, 1.0))
    gar = cr.display(sample, cr.GARAGE_STUDIO)
    expected = np.clip(np.power(sample * np.asarray(cr.GARAGE_STUDIO.tint, np.float32), cr.GARAGE_STUDIO.gamma), 0, 1)
    np.testing.assert_allclose(gar, expected, atol=1e-6)
    # Warm white balance on neutral grey: R > G > B.
    assert gar[0, 0] > gar[0, 1] > gar[0, 2]
    assert cr.GARAGE_STUDIO.ao_direct and cr.DIRECTIONAL_OCCLUSION == 0.66
    assert not cr.DAY.ao_direct and cr.DAY.tint == (1.0, 1.0, 1.0) and cr.DAY.gamma == 1.0


def test_studio_chrome_samples_packed_ssic_red_and_green():
    """Issue #550: packed studio chrome uses tex.r for diffuse and tex.g as specular/env mask
    (GPCH 20/66), responding to the texture rather than a flat untextured swatch."""
    tex_dark = np.zeros((2, 2, 4), np.uint8)
    tex_dark[..., :4] = (32, 32, 0, 255)
    tex_bright = np.zeros((2, 2, 4), np.uint8)
    tex_bright[..., :4] = (220, 220, 0, 255)
    light = np.array([0.0, 0.5, 0.866], np.float32)
    nn = np.array([[0.0, 0.0, 1.0]], np.float32)
    uv = np.array([[0.5, 0.5]], np.float32)
    ray = np.array([[0.0, 0.0, -1.0]], np.float32)
    occ = np.array([1.0], np.float32)
    c_dark, _ = cr._shade_studio(
        cr.Material("chrome", tex_dark, np.ones(3, np.float32), packed=True),
        light,
        nn,
        uv,
        occ,
        ray,
        cr.GARAGE_STUDIO,
        occ,
    )
    c_bright, _ = cr._shade_studio(
        cr.Material("chrome", tex_bright, np.ones(3, np.float32), packed=True),
        light,
        nn,
        uv,
        occ,
        ray,
        cr.GARAGE_STUDIO,
        occ,
    )
    assert float(c_bright.mean()) > 4.0 * float(c_dark.mean())


def test_studio_heldout_lighting_roundtrip_and_fit():
    """Issue #550: studio_lighting converts the 7-tuple to GARAGE_STUDIO and fit_studio recovers
    a warm contrast target on synthetic basis channels."""
    from tools.re import garage_tone_heldout as survey

    assert survey.studio_lighting([0.4, 1.15, 1.6562, 2.0, 1.3175, 0.68, 1.25]) == cr.GARAGE_STUDIO
    rng = np.random.default_rng(19)
    basis = rng.uniform(0.02, 0.35, (4, 64, 4, 3)).astype(np.float32)
    truth = np.array([0.45, 1.4, 1.8, 2.0, 1.25, 0.7, 1.3], np.float64)
    lin = np.tensordot(basis, truth[:4].astype(np.float32), axes=([2], [0]))
    lin = np.power(np.maximum(lin * np.array([truth[4], 1.0, truth[5]], np.float32), 0.0), np.float32(truth[6]))
    target = np.clip(cr._linear_to_srgb(np.clip(lin, 0.0, 1.0)) * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)
    fitted = survey.fit_studio(basis, target)
    assert survey.studio_loss(basis, target.astype(np.float32), survey._tone_batch(target), fitted) < 0.02


# --- multi-emblem atlas and per-game emblem extraction (#918) ----------------------------


def test_pack_emblem_atlas_copies_dxt5_blocks_without_recompression():
    """Issue #918: pack_emblem_atlas packs up to MAX_EMBLEMS distinct 512x256 DXT5 emblems
    by raw 4x4 block copy into EMBLEM_SLOTS, keeping slot 0 identical to the input."""
    from dsfforza.build import dsfcar

    header = bytearray(128)
    header[:4] = b"DDS "
    header[4:8] = (124).to_bytes(4, "little")
    header[12:16] = (256).to_bytes(4, "little")
    header[16:20] = (512).to_bytes(4, "little")
    header[84:88] = b"DXT5"

    def make_emblem(tag: int) -> bytes:
        body = bytearray(128 * 64 * 16)
        bx0, by0, bw, bh = g.EMBLEM_BLOCK_SRC
        for r in range(bh):
            for c in range(bw):
                off = ((by0 + r) * 128 + (bx0 + c)) * 16
                body[off : off + 16] = bytes([(tag + r + c) & 0xFF]) * 16
        return bytes(header) + bytes(body)

    e1, e2, e3 = make_emblem(0x11), make_emblem(0x55), make_emblem(0x99)
    assert g.pack_emblem_atlas([e1]) == e1
    atlas = g.pack_emblem_atlas([e1, e2, e3])
    assert len(atlas) == len(e1)
    assert dsfcar.emblem_problems(atlas) == []

    bx0, by0, bw, bh = g.EMBLEM_BLOCK_SRC
    for slot, src in enumerate((e1, e2, e3)):
        dbx, dby = g.EMBLEM_SLOTS[slot]
        for r in range(bh):
            src_off = 128 + ((by0 + r) * 128 + bx0) * 16
            dst_off = 128 + ((dby + r) * 128 + dbx) * 16
            assert atlas[dst_off : dst_off + bw * 16] == src[src_off : src_off + bw * 16]

    try:
        g.pack_emblem_atlas([e1] * (g.MAX_EMBLEMS + 1))
        raise AssertionError("expected ValueError for more than MAX_EMBLEMS")
    except ValueError:
        pass


def test_forza_emblem_logo_selects_fh1_or_fm4_with_fallback():
    """Issues #918/#928: FH1 prefers Horizon.zip E3LargeLogo -> BigshotWatermark -> Textures.zip
    PhotoMode -> Footer_HorizonLogo from FH1 only (never FM4's fallback); FM4 prefers FM4_Logo ->
    FM_Splash_Logo -> Forza_Logo3."""

    def swatch(tag: int) -> tuple[int, int, bytearray]:
        return 4, 2, bytearray([tag, 0, 0, 255] * 8)

    class FakeUI:
        def __init__(
            self,
            primary: dict[str, tuple[int, int, bytearray]],
            fallback: dict[str, tuple[int, int, bytearray]],
            horizon: dict[str, tuple[int, int, bytearray]] | None = None,
        ):
            self.primary = primary
            self.fallback = fallback
            self.horizon = horizon or {}

        def read(self, path: str):
            return self.primary.get(path)

        def read_horizon(self, path: str):
            return self.horizon.get(path)

        def _read_fallback(self, path: str):
            return self.fallback.get(path)

    ui_both = FakeUI(
        {
            g.FH1_EMBLEM_PATHS[0]: swatch(0xAA),
            g.FH1_EMBLEM_PATHS[1]: swatch(0xBB),
            g.FM4_EMBLEM_PATHS[2]: swatch(0xCC),
        },
        {
            g.FH1_EMBLEM_PATHS[0]: swatch(0xDD),
            g.FM4_EMBLEM_PATHS[0]: swatch(0xEE),
            g.FM4_EMBLEM_PATHS[2]: swatch(0xEF),
        },
        horizon={
            g.FH1_HORIZON_EMBLEM_PATHS[0]: swatch(0xA1),
            g.FH1_HORIZON_EMBLEM_PATHS[1]: swatch(0xA2),
        },
    )
    assert g.forza_emblem_logo(ui_both, "FH1").px[0] == 0xA1
    assert g.forza_emblem_logo(ui_both, "FM4").px[0] == 0xEE
    assert g.forza_emblem_logo(ui_both, None).px[0] == 0xEE

    # FH1 missing Horizon.zip falls back to PhotoMode, then Footer_HorizonLogo.
    ui_photomode = FakeUI({g.FH1_EMBLEM_PATHS[0]: swatch(0xAA)}, {})
    assert g.forza_emblem_logo(ui_photomode, "FH1").px[0] == 0xAA
    ui_footer = FakeUI(
        {g.FH1_EMBLEM_PATHS[1]: swatch(0xBB)},
        {g.FH1_EMBLEM_PATHS[0]: swatch(0xDD), g.FM4_EMBLEM_PATHS[0]: swatch(0xEE)},
    )
    assert g.forza_emblem_logo(ui_footer, "FH1").px[0] == 0xBB

    # FH1-only install (no FM4 disc): FM4 falls back to Forza_Logo3 on FH1's disc.
    ui_fh1_only = FakeUI({g.FM4_EMBLEM_PATHS[2]: swatch(0xCC)}, {})
    assert g.forza_emblem_logo(ui_fh1_only, "FM4").px[0] == 0xCC

    # FM4-only install (primary has nothing): FH1 never borrows FM4's PhotoMode, falls back to badge.
    ui_fm4_only = FakeUI({}, {g.FH1_EMBLEM_PATHS[0]: swatch(0xDD), g.FM4_EMBLEM_PATHS[0]: swatch(0xEE)})
    fh1_fallback = g.forza_emblem_logo(ui_fm4_only, "FH1")
    assert fh1_fallback.px[0] != 0xDD
    assert fh1_fallback.w > 4
    assert g.forza_emblem_logo(ui_fm4_only, "FM4").px[0] == 0xEE


def test_hires_emblem_tile_and_mipmapped_atlas():
    """Issue #928: forza_emblem_tile produces a unified 412x292 tile with zero border bleed and
    vanilla-derived drop shadow; pack_emblem_atlas(hires=True) builds a 2048x1024 12-mip DXT5
    atlas preserving mip-0 blocks raw and supporting mixed compact + legacy 512x256 inputs."""
    import struct

    from dsfforza.build import dsfcar
    from dsfforza.formats import dds as dds_fmt

    logo = g.Image(200, 80, fill=(240, 40, 20, 255))
    tile = g.forza_emblem_tile(logo)
    assert (tile.w, tile.h) == g.EMBLEM_TILE_SIZE == (412, 292)
    arr = tile.array()
    # Zero alpha on all four edges (no hard shadow clip or cross-slot bleed).
    assert int(arr[0, :, 3].max()) == 0 and int(arr[-1, :, 3].max()) == 0
    assert int(arr[:, 0, 3].max()) == 0 and int(arr[:, -1, 3].max()) == 0
    # Drop shadow pixels exist below-right of the logo (dark, semi-transparent).
    dark_shadow = (arr[:, :, 3] >= 30) & (arr[:, :, 3] <= 220) & (arr[:, :, 0] < 30)
    assert int(dark_shadow.sum()) > 100

    tile_dds = g.picture_dds(tile)
    assert len(tile_dds) == g.EMBLEM_TILE_DXT5_SIZE == 120432
    assert dsfcar.emblem_problems(tile_dds) == []

    # Legacy 512x256 emblem with solid green in CARD_SF_BOX.
    leg_img = g.Image(*g.CARD_ATLAS_SIZE)
    x0, y0, x1, y1 = g.CARD_SF_BOX
    leg_img.array()[y0 + 10 : y1 - 10, x0 + 10 : x1 - 10] = (20, 220, 40, 255)
    leg_dds = g.picture_dds(leg_img)
    assert dsfcar.emblem_problems(leg_dds) == []

    atlas = g.pack_emblem_atlas([tile_dds, leg_dds], hires=True)
    flags, h, w, pitch, _depth, mips = struct.unpack_from("<IIIIII", atlas, 8)
    caps = struct.unpack_from("<I", atlas, 108)[0]
    assert (w, h, mips, flags, caps, pitch) == (2048, 1024, 12, 0xA1007, 0x401008, 2048 * 1024)
    assert len(atlas) == 128 + 2796240

    # Slot 0 (412x292 tile): mip-0 DXT5 blocks are copied verbatim without recompression.
    atlas_stride = (2048 // 4) * 16
    tile_stride = (412 // 4) * 16
    for r in range(292 // 4):
        src_off = 128 + r * tile_stride
        dst_off = 128 + (g.CARD_SF_BOX[1] + r) * atlas_stride + g.CARD_SF_BOX[0] * 16
        assert atlas[dst_off : dst_off + tile_stride] == tile_dds[src_off : src_off + tile_stride]

    # Slot 1 (legacy 512x256): upscaled cleanly into slot 1 of mip 0.
    aw, ah, apx = dds_fmt.decode_dds(atlas)
    a_arr = np.frombuffer(apx, np.uint8).reshape(ah, aw, 4)
    sx1 = (g.CARD_SF_BOX[0] + g.EMBLEM_SLOT_DX[1]) * 4
    sy1 = (g.CARD_SF_BOX[1] + g.EMBLEM_SLOT_DY[1]) * 4
    center_px = a_arr[sy1 + 146, sx1 + 206]
    assert int(center_px[1]) > 180 and int(center_px[3]) == 255

    # Legacy downscale conversion produces a valid 512x256 DDS.
    compat = g.emblem_to_legacy_dds(tile_dds)
    assert dsfcar.emblem_problems(compat) == []
    assert len(compat) == 128 + 512 * 256
