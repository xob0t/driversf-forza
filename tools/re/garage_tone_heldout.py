"""Garage tone, #550. Run with uv run python -m tools.re.garage_tone_heldout."""

from __future__ import annotations

import csv
import math
from collections import Counter
from itertools import product
from unittest.mock import patch

import numpy as np
from tools.re import garage_framing_heldout as framing

from dsfforza import REPO
from dsfforza.build import gentle, jobpool
from dsfforza.game import car_render as cr
from dsfforza.game import gui_assets as g

OUT = REPO / "out" / "tone"
# The coordinate search in b6d76e82, research/gui-assets.md before #659.
TUNING = {
    "alfa_romeo_159_ti",
    "alfa_romeo_8c",
    "alfa_romeo_giulia_tz2",
    "alfa_romeo_spider_duetto",
    "audi_q7",
    "audi_tt_rs",
    "cadillac_xlr_v",
    "chevrolet_c10",
    "chevrolet_camaro_ss",
    "chevrolet_corvette",
}
# Deterministic 7-parameter studio search: [w_sky, w_key, w_spec, w_env, tint_r, tint_b, gamma].
STUDIO_X0 = np.array([0.45, 1.50, 1.50, 2.00, 1.22, 0.68, 1.35], np.float64)
STUDIO_STEPS = np.array([0.20, 0.40, 0.50, 0.50, 0.12, 0.12, 0.16], np.float64)
STUDIO_BOUNDS = (
    (0.0, 3.0),
    (0.2, 6.0),
    (0.0, 6.0),
    (0.0, 8.0),
    (0.8, 1.6),
    (0.4, 1.2),
    (0.8, 2.0),
)
# Legacy pre-#550 paint override thresholds kept strictly for the held-out ablation control.
LEGACY_LOW_POWER_FLOOR, LEGACY_LOW_POWER_BIAS = 2.0, 0.05


def split(names):
    groups = np.array([n.split("_")[0] for n in names])
    folds = np.unique(groups, return_inverse=True)[1] % 5
    tuned = np.array([n in TUNING for n in names])
    return folds, ~tuned, ~np.isin(groups, groups[tuned])


def albedo(scene, frame):
    """Unlit opaque base colour, unit exposure, no clear glass or shadow."""
    k = np.flatnonzero(frame.tri >= 0)
    tri = frame.tri[k]
    n, uv, _, ray = cr._surface(scene, frame.view, frame.sx, frame.sy, frame.sw, k, tri)
    mats = scene.mat[tri]
    rgba = np.zeros((frame.tri.size, 4), np.uint8)
    for i in np.unique(mats):
        mat = scene.materials[i]
        sel = np.flatnonzero(mats == i)
        tex = cr._sample(mat.texture, uv[sel]) if mat.texture is not None else None
        colour = mat.colour
        if mat.paint is not None:
            colour = mat.paint.at(-np.einsum("ij,ij->i", n[sel], ray[sel]))
        base = cr._base(mat, tex, colour, len(sel))
        rgba[k[sel], :3] = cr._linear_to_srgb(base) * 255 + 0.5
    rgba[k, 3] = 255
    return rgba.reshape(frame.view.height, frame.view.width, 4)


def placement(studio, ink, coeff):
    crop = studio.bbox(4)
    car = studio.crop(*crop)
    box = car.bbox(250)
    w, h, x, y = g._picture_fit(car.array()[..., 3] > 250, box, ink, coeff)
    right, bottom = math.ceil(box[2] * w / car.w), math.ceil(box[3] * h / car.h)

    def place(image):
        out = g.Image(*g.PICTURE_SIZE)
        fitted = image.crop(*crop).resize(w, h)
        out.paste(g._fit_shadow(fitted, x, y, right, bottom), x, y)
        return out.array()

    return place


# Legacy coarse grid kept for unit test compatibility (test_grid_objective_matches_rgb_and_picture_tone).
LIGHT_GRID = np.array(list(product((0.5, 1, 2, 4), (0.5, 1, 2), (0.5, 1, 2), (0.5, 1, 2), (0, 0.5, 1))))


def occlusion_lift(lift):
    sky = cr._sky_occlusion

    def lifted(ao, ny):
        return lift + (1 - lift) * sky(ao, ny)

    return patch.object(cr, "_sky_occlusion", lifted)


def grid_loss(linear, target):
    rgb = (cr._linear_to_srgb(linear * cr.EXPOSURE) * 255 + 0.5).astype(np.uint8)
    diff = np.abs(rgb.astype(float) - target).mean(axis=(1, 2)) / 255
    high = rgb.max(axis=2) / 255
    low = rgb.min(axis=2) / 255
    sat = (high - low) / np.maximum(high, 1.0e-6)
    values = np.vstack(
        (
            np.percentile(high, [10, 50, 90, 99], axis=1),
            np.percentile(sat, [25, 50, 75], axis=1),
            ((high > 0.8) & (sat < 0.25)).mean(axis=1),
        )
    )
    return diff + np.abs(values - tone(target)[:, None]).mean(axis=0)


def studio_lighting(params) -> cr.Lighting:
    """Convert fitted 7-tuple (w_sky, w_key, w_spec, w_env, tint_r, tint_b, gamma) to a Lighting."""
    w_sky, w_key, w_spec, w_env, tint_r, tint_b, gamma = (round(float(v), 4) for v in params)
    return cr.Lighting(
        "garage",
        env=w_env,
        ambient=round(w_sky / cr.SKY_AMBIENT, 6),
        key=round(w_key / cr.KEY_POWER, 6),
        spec=w_spec,
        tint=(tint_r, 1.0, tint_b),
        gamma=gamma,
        ground=0.0,
        haze=0.0,
        ao_direct=True,
    )


def _area_weights(src_n: int, dst_n: int) -> np.ndarray:
    scale = src_n / dst_n
    mat = np.zeros((dst_n, src_n), np.float32)
    for i in range(dst_n):
        f0, f1 = i * scale, (i + 1) * scale
        for j in range(int(f0), min(src_n, int(math.ceil(f1)))):
            mat[i, j] = min(f1, j + 1) - max(f0, j)
        mat[i] /= max(float(mat[i].sum()), 1e-9)
    return mat


def _resize_linear_stack(ch_hw3: np.ndarray, crop, w: int, h: int, x: int, y: int) -> np.ndarray:
    x0, y0, x1, y1 = crop
    sub = ch_hw3[:, y0:y1, x0:x1, :]
    c, sh, sw, _ = sub.shape
    tmp = np.einsum("ij,cjkl->cikl", _area_weights(sh, h), sub)
    res = np.einsum("cikl,mk->ciml", tmp, _area_weights(sw, w))
    out = np.zeros((c, g.PICTURE_SIZE[1], g.PICTURE_SIZE[0], 3), np.float32)
    dx0, dy0 = max(0, x), max(0, y)
    dx1, dy1 = min(g.PICTURE_SIZE[0], x + w), min(g.PICTURE_SIZE[1], y + h)
    if dx0 < dx1 and dy0 < dy1:
        out[:, dy0:dy1, dx0:dx1, :] = res[:, dy0 - y : dy1 - y, dx0 - x : dx1 - x, :]
    return out


def _basis_4(scene: cr.Scene, frame: cr.Frame) -> tuple[np.ndarray, np.ndarray]:
    """Four linear studio basis images (sky, key, spec, env) via production cr.shade."""
    lt_basis = (
        cr.Lighting(
            "b_sky", env=0.0, ambient=1.0 / cr.SKY_AMBIENT, key=0.0, spec=0.0, ground=0.0, haze=0.0, ao_direct=True
        ),
        cr.Lighting(
            "b_key", env=0.0, ambient=0.0, key=1.0 / cr.KEY_POWER, spec=0.0, ground=0.0, haze=0.0, ao_direct=True
        ),
        cr.Lighting("b_spec", env=0.0, ambient=0.0, key=0.0, spec=1.0, ground=0.0, haze=0.0, ao_direct=True),
        cr.Lighting("b_env", env=1.0, ambient=0.0, key=0.0, spec=0.0, ground=0.0, haze=0.0, ao_direct=True),
    )
    h, w = frame.view.height, frame.view.width
    ch = np.empty((4, h, w, 3), np.float32)
    alpha = None
    for idx, lt in enumerate(lt_basis):
        col, a = cr.shade(scene, frame, lt, shadow=False)
        ch[idx] = col.reshape(h, w, 3)
        alpha = a.reshape(h, w)
    return ch, alpha


def sample_basis(task):
    archive, sid, ink, rgba, training = task
    scene = cr.load_scene(archive, sid, interior=False)
    size = 512
    frame = cr.rasterize(scene, cr._View(scene, cr.VANILLA_CAMERA, size, size))
    ch, alpha = _basis_4(scene, frame)
    rgba_dummy = np.zeros((size, size, 4), np.uint8)
    rgba_dummy[..., 3] = np.clip(alpha * 255 + 0.5, 0, 255).astype(np.uint8)
    img_dummy = g.Image.from_array(rgba_dummy)
    crop = img_dummy.bbox(4)
    car = img_dummy.crop(*crop)
    box = car.bbox(250)
    solid_crop = car.array()[..., 3] > 250
    placed_cache = {}
    out = {}
    for key, (coeff, mask) in training.items():
        ckey = tuple(np.round(coeff, 6).ravel().tolist())
        if ckey not in placed_cache:
            w, h, x, y = g._picture_fit(solid_crop, box, ink, coeff)
            placed = _resize_linear_stack(ch, crop, w, h, x, y)
            a_img = g.Image(*g.PICTURE_SIZE)
            a_img.paste(img_dummy.crop(*crop).resize(w, h), x, y)
            placed_cache[ckey] = (placed, a_img.array()[..., 3] >= 250)
        placed, am = placed_cache[ckey]
        yy, xx = np.nonzero(mask & am)
        sel = np.linspace(0, len(yy) - 1, 1024, dtype=int)
        out[key] = (
            placed[:, yy[sel], xx[sel], :].transpose(1, 0, 2).astype(np.float16),
            rgba[yy[sel], xx[sel], :3],
        )
    return out


def _tone_batch(rgb_cp3: np.ndarray) -> np.ndarray:
    high = rgb_cp3.max(axis=2) / 255.0
    low = rgb_cp3.min(axis=2) / 255.0
    sat = (high - low) / np.maximum(high, 1e-6)
    return np.column_stack(
        (
            np.percentile(high, [10, 50, 90, 99], axis=1).T,
            np.percentile(sat, [25, 50, 75], axis=1).T,
            ((high > 0.8) & (sat < 0.25)).mean(axis=1),
        )
    )


def studio_loss(basis_cp43: np.ndarray, tgt_cp3: np.ndarray, tgt_tone: np.ndarray, params: np.ndarray) -> float:
    w_sky, w_key, w_spec, w_env, tint_r, tint_b, gamma = params
    lin = np.tensordot(basis_cp43, np.array([w_sky, w_key, w_spec, w_env], np.float32), axes=([2], [0]))
    lin = np.maximum(lin * np.array([tint_r, 1.0, tint_b], np.float32), 0.0)
    if abs(gamma - 1.0) > 1e-4:
        lin = np.power(lin, np.float32(gamma))
    pred = np.clip(cr._linear_to_srgb(np.clip(lin, 0.0, 1.0)) * 255.0 + 0.5, 0.0, 255.0)
    rgb_mae = float(np.abs(pred - tgt_cp3).mean() / 255.0)
    tone_mae = float(np.abs(_tone_batch(pred) - tgt_tone).mean())
    return rgb_mae + tone_mae


def fit_studio(basis_cp43: np.ndarray, tgt_cp3: np.ndarray) -> np.ndarray:
    """Deterministic coordinate search over the 7 studio light/tone parameters."""
    b32 = basis_cp43.astype(np.float32)
    t32 = tgt_cp3.astype(np.float32)
    tgt_tone = _tone_batch(t32)
    x = STUDIO_X0.copy()
    best = studio_loss(b32, t32, tgt_tone, x)
    steps = STUDIO_STEPS.copy()
    for _ in range(5):
        improved = True
        while improved:
            improved = False
            for j, (lo, hi) in enumerate(STUDIO_BOUNDS):
                for sgn in (1.0, -1.0):
                    cand = x.copy()
                    cand[j] = np.clip(x[j] + sgn * steps[j], lo, hi)
                    if cand[j] == x[j]:
                        continue
                    val = studio_loss(b32, t32, tgt_tone, cand)
                    if val < best - 1e-5:
                        best, x = val, cand
                        improved = True
                        break
        steps *= 0.5
    return np.round(x, 4)


def training_mask(rgba, ref, known):
    x, y, r, b = g.PANEL
    mask = np.ones(known.shape, bool)
    diff = np.abs(rgba[:, :, :3] - ref).sum(axis=2)
    mask[y:b, x:r] = (known & (diff > 40))[y:b, x:r]
    mask[:, : g.FIT_LEFT] = False
    return mask & (rgba[:, :, 3] >= 200)


def study_splits(names):
    folds, _, unseen = split(names)
    strict = unseen & np.array([n.split("_")[0] not in ("nissan", "shelby") for n in names])
    for group, subset in (("all", np.ones(len(names), bool)), ("strict", strict)):
        for fold in range(5):
            yield (group, fold), np.flatnonzero(subset & (folds != fold)), np.flatnonzero(subset & (folds == fold))


def train_lights(pics, stats, archive, inks):
    names = [n for n, _, _ in pics]
    tasks = [(archive, stats[n][0]) for n in names]
    with jobpool.executor(4, "tone", 500_000_000, initializer=framing.init) as pool:
        shapes = list(pool.map(framing.silhouette, tasks))
    training = [{} for _ in pics]
    fits = {}
    splits = [*study_splits(names), (("all", -1), np.arange(len(names)), np.array([], int))]
    with jobpool.acquire("tone", 800_000_000):
        aspects = np.array([c.shape[1] / c.shape[0] for c, _, _ in shapes])
        for key, train, _ in splits:
            makers = [stats[names[i]][1] for i in train]
            ref, known = g._multi_maker_dxt5_ref([pics[i][1] for i in train], makers)
            masks = [training_mask(pics[i][2], ref, known) for i in train]
            boxes = np.array([framing.bounds(mask, aspects[i]) for mask, i in zip(masks, train, strict=True)])
            fits[key] = framing.theil_sen(aspects[train], boxes[:, [0, 2, 3]])
            for i, mask in zip(train, masks, strict=True):
                training[i][key] = (fits[key], mask)
    tasks = [(archive, stats[n][0], inks[i], rgba, training[i]) for i, (n, _, rgba) in enumerate(pics)]
    with jobpool.executor(4, "light grid", 700_000_000, initializer=framing.init) as pool:
        rows = list(pool.map(sample_basis, tasks))
    choices = {}
    with jobpool.acquire("tone", 800_000_000):
        for key, train, test in splits:
            tr_b = np.stack([rows[i][key][0] for i in train])
            tr_t = np.stack([rows[i][key][1] for i in train])
            winner = fit_studio(tr_b, tr_t)
            print("studio", key, len(train), len(test), winner.tolist(), flush=True)
            choices[key] = winner
    full_lt = studio_lighting(choices[("all", -1)])
    if full_lt != cr.GARAGE_STUDIO:
        raise ValueError(f"update GARAGE_STUDIO to {full_lt}")
    return fits, choices


def _legacy_scene(archive, sid):
    """Pre-#550 studio scene: untextured chrome swatch [0.85, 0.86, 0.88] and LOW_POWER override."""
    scene = cr.load_scene(archive, sid, interior=False)
    for mat in scene.materials:
        if mat.kind == "chrome":
            mat.texture, mat.packed = None, False
            mat.colour = np.array([0.85, 0.86, 0.88], np.float32)
        if mat.paint is not None and (
            mat.paint.power < LEGACY_LOW_POWER_FLOOR or mat.paint.bias > LEGACY_LOW_POWER_BIAS
        ):
            p = mat.paint
            mat.paint = cr.Paint(
                p.c2,
                p.c3,
                max(p.power, LEGACY_LOW_POWER_FLOOR),
                min(p.bias, LEGACY_LOW_POWER_BIAS),
                p.metallic,
                p.reflection,
            )
    return scene


def _paint_override_scene(scene: cr.Scene) -> tuple[cr.Scene, bool]:
    """Copy `scene` with only the legacy LOW_POWER_FLOOR/LOW_POWER_BIAS override restored."""
    p0 = scene.info["paint"]
    affected = p0.power < LEGACY_LOW_POWER_FLOOR or p0.bias > LEGACY_LOW_POWER_BIAS
    if not affected:
        return scene, False
    p_ov = cr.Paint(
        p0.c2,
        p0.c3,
        max(p0.power, LEGACY_LOW_POWER_FLOOR),
        min(p0.bias, LEGACY_LOW_POWER_BIAS),
        p0.metallic,
        p0.reflection,
    )
    mats = [cr.Material(**{**m.__dict__, "paint": p_ov}) if m.paint is not None else m for m in scene.materials]
    return cr.Scene(
        scene.pos,
        scene.nrm,
        scene.uv,
        scene.ao,
        scene.mat,
        mats,
        scene.inside,
        scene.lamp,
        scene.lamps,
        scene.tag,
        scene.info,
        scene.trans_order,
        scene.fibre,
    ), True


def inputs():
    gentle.apply()
    framing.init()
    OUT.mkdir(parents=True, exist_ok=True)
    stats = {}
    for sid, f in sorted(g.vanilla_stats().items()):
        stats.setdefault(f["Picture1"], (sid, int(f["Manufacturer"]), int(f["Model"])))
    pics = g._vanilla_picture_records(g.vanilla_file("Install/gui.sp"))
    names = [n for n, _, _ in pics]
    if len(set(names)) != 142 or len(names) != 142 or not TUNING.issubset(names):
        raise ValueError("expected 142 distinct vanilla pictures including all ten tuning cars")
    return pics, stats, g.game_paths.vanilla(None), framing.glyph_masks(names, stats)


# Search in integral card pixels and 8-bit alpha.
SHAPES = list(product(range(1, 6), range(-12, 5), range(3, 12)))
PEAKS = np.arange(70, 121, 2)


def peak_losses(model, target):
    """Mean |target - peak * model| for each peak, without a pixels x peaks temporary."""
    pivot = np.full_like(target, np.inf)
    np.divide(target, model, out=pivot, where=model > 0)
    bins = np.searchsorted(PEAKS, pivot)

    def signed(values):
        flips = np.bincount(bins, weights=values, minlength=len(PEAKS) + 1).cumsum()[:-1]
        return values.sum() - 2 * flips

    return (signed(target) - PEAKS * signed(model)) / len(target)


def shadow_loss(alpha):
    """Self-shadow of one reference silhouette, independent of all other cards."""
    from PIL import Image, ImageFilter

    strip = alpha[g.PANEL[3] :]
    solid = strip >= 250
    edge = len(strip) - 1 - solid[::-1].argmax(axis=0)
    y, x = np.nonzero(solid.any(axis=0) & (np.arange(len(strip))[:, None] >= edge + 2))
    mask = Image.fromarray(solid.astype(np.uint8) * 255)
    target = strip[y, x].astype(float)
    blurred = {s: np.asarray(mask.filter(ImageFilter.GaussianBlur(s))) for s in {shape[0] for shape in SHAPES}}
    rows = []
    for sigma, dx, dy in SHAPES:
        model = blurred[sigma][np.maximum(y - dy, 0), np.clip(x - dx, 0, len(edge) - 1)] / 255
        rows.append(peak_losses(model, target))
    return np.array(rows)


def fit_shadow(losses, heights):
    means = losses.mean(axis=0)
    i, j = np.unravel_index(means.argmin(), means.shape)
    sigma, dx, dy = SHAPES[i]
    return dx, dy, sigma, int(PEAKS[j]), float(np.median(heights))


def shadow_card(alpha, ink, coeff, params):
    rgba = np.zeros((*alpha.shape, 4), np.uint8)
    rgba[..., 3] = alpha
    cr._garage_shadow(rgba, params)
    image = g.Image.from_array(rgba)
    return placement(image, ink, coeff)(image)[..., 3]


def render(task):
    archive, sid, ink, plans, shadow = task
    scene = cr.load_scene(archive, sid, interior=False)
    frame = cr.rasterize(scene, cr._View(scene, cr.VANILLA_CAMERA, *g.RENDER_SIZE))
    old_scene = _legacy_scene(archive, sid)
    studio = g.Image.from_array(cr.to_rgba(*cr.shade(old_scene, frame, cr.DAY), *g.RENDER_SIZE, cr.DAY))
    base = g.Image.from_array(albedo(scene, frame))
    places = {group: placement(studio, ink, coeff) for group, (coeff, _) in plans.items()}
    images = {}
    ov_scene, affected = _paint_override_scene(scene)
    images["affected"] = affected
    for group, place in places.items():
        lt = studio_lighting(plans[group][1])
        gar_img = g.Image.from_array(cr.to_rgba(*cr.shade(scene, frame, lt), *g.RENDER_SIZE, lt))
        images[group + "studio"] = place(studio)
        images[group + "albedo"] = place(base)
        images[group + "garage"] = place(gar_img)
        if affected:
            ov_img = g.Image.from_array(cr.to_rgba(*cr.shade(ov_scene, frame, lt), *g.RENDER_SIZE, lt))
            images[group + "override"] = place(ov_img)
        else:
            images[group + "override"] = images[group + "garage"]
    bare = cr.to_rgba(*cr.shade(scene, frame, cr.GARAGE_STUDIO, shadow=False), *g.RENDER_SIZE, cr.GARAGE_STUDIO)
    images["floor"] = shadow_card(bare[..., 3], ink, plans[""][0], shadow)
    missing = {m.kind for m in scene.materials if m.texture is None and m.kind not in (*cr.PAINT_KINDS, "glass")}
    del scene, old_scene, ov_scene, frame
    scene = cr.load_scene(archive, sid, interior=False, physical=True)
    frame = cr.rasterize(scene, cr._View(scene, cr.VANILLA_CAMERA, *g.RENDER_SIZE))
    lamps = cr.dsf_lamp_rgb(scene.lamps, cr.DAY_LIT)
    colour, alpha = cr.shade(scene, frame, cr.DAY_LIT, lamps)
    day = g.Image.from_array(cr.to_rgba(colour, alpha, *g.RENDER_SIZE, cr.DAY_LIT))
    for group, place in places.items():
        images[group + "day_lit"] = place(day)
    return images, missing


def train_shadows(pics, stats):
    names = [n for n, _, _ in pics]
    folds = split(names)[0]
    with jobpool.executor(4, "floor", 400_000_000, initializer=framing.init) as pool:
        losses = np.array(list(pool.map(shadow_loss, [rgba[..., 3] for _, _, rgba in pics])))
    params = {}
    with jobpool.acquire("tone", 600_000_000):
        for fold in range(-1, 5):
            train = np.flatnonzero(folds != fold)
            records = [pics[i] for i in train]
            makers = [stats[n][1] for n, _, _ in records]
            boxes = framing.training_boxes(records, makers, np.ones(len(train)))
            params[fold] = fit_shadow(losses[train], boxes[:, 0])
            print("floor", fold, params[fold], flush=True)
    if params[-1] != cr.GARAGE_SHADOW:
        raise ValueError(f"update GARAGE_SHADOW to {params[-1]}")
    return params


def survey():
    pics, stats, archive, inks = inputs()
    names = [n for n, _, _ in pics]
    folds = split(names)[0]
    fits, lights = train_lights(pics, stats, archive, inks)
    shadows = train_shadows(pics, stats)
    plans = [{} for _ in names]
    for key, _, test in study_splits(names):
        for i in test:
            plans[i]["" if key[0] == "all" else "strict_"] = fits[key], lights[key]
    tasks = [(archive, stats[n][0], inks[i], plans[i], shadows[folds[i]]) for i, n in enumerate(names)]
    with jobpool.executor(4, "tone", 900_000_000, initializer=framing.init) as pool:
        for i, (images, missing) in enumerate(pool.map(render, tasks)):
            np.savez(OUT / names[i], **images, missing=sorted(missing))
            print(i + 1, names[i], flush=True)
    return pics


def tone(rgb):
    """Use picture_tone on exactly the same pixels for every method.

    A single opaque row at y=0 is outside PANEL, so its RGB is never
    thresholded against a backdrop. Leave the excluded logo strip empty.
    """
    if not len(rgb):
        raise ValueError("no common opaque pixels")
    row = g.Image(g.FIT_LEFT + len(rgb), 1)
    row.array()[0, g.FIT_LEFT :, :3] = rgb
    row.array()[0, g.FIT_LEFT :, 3] = 255
    values = g.picture_tone(row, row)
    return np.array([values[k] for k in g.TONE_KEYS])


def errors(rgba, images, backdrop):
    mask = g.vanilla_car_mask(g.Image.from_array(rgba), backdrop)
    for im in images.values():
        mask &= im[..., 3] >= 250
    actual = rgba[mask, :3]
    target = tone(actual)
    result = {}
    for mode, image in images.items():
        rgb = image[mask, :3]
        delta = np.abs(tone(rgb) - target)
        mae = np.mean(np.abs(rgb.astype(float) - actual)) / 255
        result[mode] = [mae, delta.mean(), *delta, len(actual)]
    return result


def profile(alpha):
    """Alpha at d=1,2,... below each column's last solid pixel below PANEL.

    Keep zeros. A column without a visible solid edge or a sample beyond
    the image has no observation, distinct from measured transparency.
    """
    strip = alpha[g.PANEL[3] :]
    solid = strip >= 250
    bottom = len(strip) - 1 - solid[::-1].argmax(axis=0)
    rows = bottom + np.arange(1, len(strip))[:, None]
    valid = solid.any(axis=0) & (rows < len(strip))
    out = np.full(rows.shape, np.nan)
    y, x = np.nonzero(valid)
    out[y, x] = strip[rows[y, x], x] / 255
    return out


def median_profiles(actual, folds):
    """A screen-space control. Each offset uses only other prefixes' alpha."""
    predictions = np.zeros((*actual.shape[:2], 1))
    for fold in np.unique(folds):
        train = actual[folds != fold]
        observed = np.isfinite(train).any(axis=(0, 2))
        curve = np.zeros(actual.shape[1])
        curve[observed] = np.nanmedian(train[:, observed], axis=(0, 2))
        predictions[folds == fold, :, 0] = curve
    return predictions


def shadow_scores(names, profiles):
    with (OUT / "shadow.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["picture", "mode", "offset", "columns", "mean", "p50", "p90", "max"])
        for name, pair in zip(names, profiles, strict=True):
            for mode, values in zip(("vanilla", "studio", "floor"), pair, strict=True):
                for i, row in enumerate(values, 1):
                    valid = row[np.isfinite(row)]
                    if len(valid):
                        writer.writerow([name, mode, i, len(valid), valid.mean(), *np.percentile(valid, [50, 90, 100])])
    actual, studio, floor = np.array(profiles).transpose(1, 0, 2, 3)
    for mode, values in (("vanilla", actual), ("studio", studio), ("floor", floor)):
        print(mode, "median picture peak", np.median(np.nanmax(values, axis=(1, 2))))
        for d in (1, 2, 4, 8, 12, 16):
            row = values[:, d - 1]
            ok = np.isfinite(row).any(axis=1)
            print(d, ok.sum(), "pictures, mean alpha", np.nanmean(row[ok], axis=1).mean())
    paired = np.isfinite(studio) & np.isfinite(actual)
    control = median_profiles(actual, split(names)[0])
    losses = (np.abs(studio - actual), actual, np.abs(control - actual), np.abs(floor - actual))

    def means(mask, errors):
        return np.column_stack([np.nanmean(np.where(mask, d, np.nan), axis=(1, 2)) for d in errors])

    print("original shadow / absent / median", means(paired, losses[:3]).mean(axis=0))
    paired &= np.isfinite(floor)
    if not paired.any(axis=(1, 2)).all():
        raise ValueError("missing paired shadow profile")
    return means(paired, losses)


def report(names, scores, shadows, affected):
    folds, holdout, unseen = split(names)
    with (OUT / "errors.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "picture",
                "fold",
                "held_out",
                "unseen_prefix",
                "affected",
                "mode",
                "rgb",
                "tone",
                *g.TONE_KEYS,
                "pixels",
                "shadow",
                "no_shadow",
                "median_profile",
                "fitted_shadow",
            ]
        )
        for i, name in enumerate(names):
            for mode, rows in scores.items():
                if np.isfinite(rows[i, 0]):
                    writer.writerow([name, folds[i], holdout[i], unseen[i], affected[i], mode, *rows[i], *shadows[i]])
    strict = np.isfinite(scores["strict_garage"][:, 0])
    for label, subset in (
        ("all", np.ones(len(names), bool)),
        ("held out", holdout),
        ("unseen", unseen),
        ("affected", affected),
        ("affected strict", affected & strict),
        ("strict", strict),
    ):
        use_strict = label in ("strict", "affected strict")
        modes = {k: v for k, v in scores.items() if k.startswith("strict_") == use_strict}
        for f in range(5):
            sel = subset & (folds == f)
            if sel.any():
                print(label, f, sel.sum(), {k: np.round(v[sel, :2].mean(axis=0), 5).tolist() for k, v in modes.items()})
        print(label, subset.sum(), "RGB tone", *g.TONE_KEYS, "pixels")
        base = modes["strict_garage" if use_strict else "garage"]
        for mode, rows in modes.items():
            wins = np.sum(base[subset, :2] < rows[subset, :2], axis=0)
            print(mode, rows[subset].mean(axis=0).round(5), "garage wins", wins)
        wins = np.sum(shadows[subset, 3:] < shadows[subset, :3], axis=0)
        print("shadow / absent / median / fitted", shadows[subset].mean(axis=0), "fit wins", wins)


def evaluate(pics):
    backdrop, _ = g.vanilla_backdrop_with_coverage(cache_dir=OUT, fill_unknown=True)
    with jobpool.acquire("tone", 800_000_000):
        rows, profiles, missing, affected = [], [], Counter(), []
        for name, _, rgba in pics:
            with np.load(OUT / f"{name}.npz") as data:
                modes = ("studio", "day_lit", "albedo", "garage", "override")
                images = {mode: data[mode] for mode in modes}
                row = errors(rgba, images, backdrop)
                if "strict_garage" in data:
                    strict = {"strict_" + mode: data["strict_" + mode] for mode in modes}
                    row.update(errors(rgba, strict, backdrop))
                rows.append(row)
                missing.update(data["missing"].tolist())
                affected.append(bool(data["affected"]))
                profiles.append((profile(rgba[..., 3]), profile(images["studio"][..., 3]), profile(data["floor"])))
        names = [n for n, _, _ in pics]
        blank = np.full(len(g.TONE_KEYS) + 3, np.nan)
        scores = {mode: np.array([r.get(mode, blank) for r in rows]) for mode in sorted(set().union(*rows))}
        print("pictures with textureless classes", missing)
        report(names, scores, shadow_scores(names, profiles), np.array(affected))


if __name__ == "__main__":
    evaluate(survey())
