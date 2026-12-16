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


# Coarse powers-of-two search, equal weights for RGB and tone MAE.
# Occlusion lift 0 leaves the current sky estimate intact, 1 fills every cavity.
LIGHT_GRID = np.array(list(product((0.5, 1, 2, 4), (0.5, 1, 2), (0.5, 1, 2), (0.5, 1, 2), (0, 0.5, 1))))


def occlusion_lift(lift):
    sky = cr._sky_occlusion

    def lifted(ao, ny):
        return lift + (1 - lift) * sky(ao, ny)

    return patch.object(cr, "_sky_occlusion", lifted)


def basis(scene, frame, lift):
    # Through-glass coefficients are independent of the light in studio mode.
    # This also scales the haze with ambient and the specular with the key.
    with occlusion_lift(lift):
        return np.stack(
            [cr.shade(scene, frame, cr.Lighting("basis", *weights), shadow=False)[0] for weights in np.eye(3)]
        )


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


def sample_grid(task):
    archive, sid, ink, rgba, training = task
    scene = cr.load_scene(archive, sid)
    size = g.PICTURE_SIZE[1]
    frame = cr.rasterize(scene, cr._View(scene, cr.VANILLA_CAMERA, size, size))
    solid = (frame.tri >= 0).reshape(size, size)
    box = g._mask_box(solid)
    samples = {}
    for key, (coeff, mask) in training.items():
        w, h, x, y = g._picture_fit(solid, box, ink, coeff)
        yy, xx = np.nonzero(mask)
        sx = np.floor((xx + 0.5 - x) * size / w).astype(int)
        sy = np.floor((yy + 0.5 - y) * size / h).astype(int)
        ok = (sx >= 0) & (sx < size) & (sy >= 0) & (sy < size)
        idx = np.flatnonzero(ok)
        idx = idx[solid[sy[idx], sx[idx]]]
        idx = idx[np.linspace(0, len(idx) - 1, 512, dtype=int)]
        samples[key] = (sy[idx] * size + sx[idx], rgba[yy[idx], xx[idx], :3])
    losses = {key: np.empty(len(LIGHT_GRID)) for key in samples}
    for lift in np.unique(LIGHT_GRID[:, 4]):
        channels = basis(scene, frame, lift)
        sel = LIGHT_GRID[:, 4] == lift
        scales = LIGHT_GRID[sel, :3] * LIGHT_GRID[sel, 3:4]
        for key, (k, target) in samples.items():
            pred = (scales @ channels[:, k].reshape(3, -1)).reshape(len(scales), -1, 3)
            losses[key][sel] = grid_loss(pred, target)
    return losses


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
    with jobpool.acquire("tone", 800_000_000):
        aspects = np.array([c.shape[1] / c.shape[0] for c, _, _ in shapes])
        for key, train, _ in study_splits(names):
            makers = [stats[names[i]][1] for i in train]
            ref, known = g._multi_maker_dxt5_ref([pics[i][1] for i in train], makers)
            masks = [training_mask(pics[i][2], ref, known) for i in train]
            boxes = np.array([framing.bounds(mask, aspects[i]) for mask, i in zip(masks, train, strict=True)])
            fits[key] = framing.theil_sen(aspects[train], boxes[:, [0, 2, 3]])
            for i, mask in zip(train, masks, strict=True):
                training[i][key] = (fits[key], mask)
    tasks = [(archive, stats[n][0], inks[i], rgba, training[i]) for i, (n, _, rgba) in enumerate(pics)]
    with jobpool.executor(4, "light grid", 700_000_000, initializer=framing.init) as pool:
        rows = list(pool.map(sample_grid, tasks))
    choices = {}
    for key, train, test in study_splits(names):
        loss = np.mean([rows[i][key] for i in train], axis=0)
        winner = LIGHT_GRID[loss.argmin()]
        print(key, len(train), len(test), winner, loss.min(), flush=True)
        choices[key] = winner
    return fits, choices


def selected_light(scene, frame, params):
    env, ambient, key, exposure, lift = map(float, params)
    with occlusion_lift(lift):
        colour, alpha = cr.shade(scene, frame, cr.Lighting("refit", env, ambient, key))
    return g.Image.from_array(cr.to_rgba(colour * exposure, alpha, *g.RENDER_SIZE))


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
    # Start with positive residuals and flip their sign as each crosses zero.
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
    # The first row includes edge antialiasing. Fit on d >= 2, score on d >= 1.
    y, x = np.nonzero(solid.any(axis=0) & (np.arange(len(strip))[:, None] >= edge + 2))
    mask = Image.fromarray(solid.astype(np.uint8) * 255)
    target = strip[y, x].astype(float)
    blurred = {s: np.asarray(mask.filter(ImageFilter.GaussianBlur(s))) for s in {shape[0] for shape in SHAPES}}
    rows = []
    for sigma, dx, dy in SHAPES:
        # Extend the first visible row up under the panel.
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
    scene = cr.load_scene(archive, sid)
    frame = cr.rasterize(scene, cr._View(scene, cr.VANILLA_CAMERA, *g.RENDER_SIZE))
    studio = g.Image.from_array(cr.to_rgba(*cr.shade(scene, frame), *g.RENDER_SIZE))
    base = g.Image.from_array(albedo(scene, frame))
    places = {group: placement(studio, ink, coeff) for group, (coeff, _) in plans.items()}
    images = {}
    for group, place in places.items():
        images[group + "studio"] = place(studio)
        images[group + "albedo"] = place(base)
        images[group + "refit"] = place(selected_light(scene, frame, plans[group][1]))
    # Actual garage pipeline, with its own tight crop and overflow strips.
    bare = cr.to_rgba(*cr.shade(scene, frame, shadow=False), *g.RENDER_SIZE)
    images["floor"] = shadow_card(bare[..., 3], ink, plans[""][0], shadow)
    missing = {m.kind for m in scene.materials if m.texture is None and m.kind not in (*cr.PAINT_KINDS, "glass")}
    # Change only the two picture overrides. Keep entry zero, materials,
    # geometry, exposure and even the rasterized samples fixed.
    with patch.object(cr, "picture_paint", cr.Paint):
        raw = cr.load_scene(archive, sid)
    images["affected"] = scene.info["paint"] != raw.info["paint"]
    images["raw"] = (
        places[""](g.Image.from_array(cr.to_rgba(*cr.shade(raw, frame), *g.RENDER_SIZE)))
        if images["affected"]
        else images["studio"]
    )
    del scene, raw, frame
    scene = cr.load_scene(archive, sid, physical=True)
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
    # Compare at common offsets, aligned to each image's own lower contour.
    # Preserve unpaired profiles too, including all observable vanilla tails.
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

    # The tight crop can move the last solid sample. Reproduce #698 first,
    # then score every method on exactly the same three-way support.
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
    strict = np.isfinite(scores["strict_studio"][:, 0])
    for label, subset in (
        ("all", np.ones(len(names), bool)),
        ("held out", holdout),
        ("unseen", unseen),
        ("affected", affected),
        ("affected strict", affected & strict),
        ("strict", strict),
    ):
        modes = {k: v for k, v in scores.items() if k.startswith("strict_") == (label == "strict")}
        for f in range(5):
            sel = subset & (folds == f)
            if sel.any():
                print(label, f, sel.sum(), {k: np.round(v[sel, :2].mean(axis=0), 5).tolist() for k, v in modes.items()})
        print(label, subset.sum(), "RGB tone", *g.TONE_KEYS, "pixels")
        base = modes["strict_studio" if label == "strict" else "studio"]
        for mode, rows in modes.items():
            wins = np.sum(base[subset, :2] < rows[subset, :2], axis=0)
            print(mode, rows[subset].mean(axis=0).round(5), "studio wins", wins)
        wins = np.sum(shadows[subset, 3:] < shadows[subset, :3], axis=0)
        print("shadow / absent / median / fitted", shadows[subset].mean(axis=0), "fit wins", wins)


def evaluate(pics):
    backdrop, _ = g.vanilla_backdrop_with_coverage(cache_dir=OUT, fill_unknown=True)
    with jobpool.acquire("tone", 800_000_000):
        rows, profiles, missing, affected = [], [], Counter(), []
        for name, _, rgba in pics:
            with np.load(OUT / f"{name}.npz") as data:
                modes = ("studio", "day_lit", "albedo", "refit")
                images = {mode: data[mode] for mode in (*modes, "raw")}
                row = errors(rgba, images, backdrop)
                if "strict_studio" in data:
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
