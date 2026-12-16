"""Garage tone, #550. Run with uv run python -m tools.re.garage_tone_heldout."""

from __future__ import annotations

import csv
import math
from collections import Counter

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


def render(task):
    archive, sid, ink, coeff = task
    scene = cr.load_scene(archive, sid)
    frame = cr.rasterize(scene, cr._View(scene, cr.VANILLA_CAMERA, *g.RENDER_SIZE))
    studio = g.Image.from_array(cr.to_rgba(*cr.shade(scene, frame), *g.RENDER_SIZE))
    # Use the same placement and scale for all three. As in render_car and
    # compose_picture, only the shadow can fall outside the fitted box.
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

    images = {"studio": place(studio), "albedo": place(g.Image.from_array(albedo(scene, frame)))}
    missing = {m.kind for m in scene.materials if m.texture is None and m.kind not in (*cr.PAINT_KINDS, "glass")}
    del scene, frame
    scene = cr.load_scene(archive, sid, physical=True)
    frame = cr.rasterize(scene, cr._View(scene, cr.VANILLA_CAMERA, *g.RENDER_SIZE))
    lamps = cr.dsf_lamp_rgb(scene.lamps, cr.DAY_LIT)
    colour, alpha = cr.shade(scene, frame, cr.DAY_LIT, lamps)
    images["day_lit"] = place(g.Image.from_array(cr.to_rgba(colour, alpha, *g.RENDER_SIZE, cr.DAY_LIT)))
    return images, missing


def framing_fits(pics, stats, archive, folds):
    tasks = [(archive, stats[n][0]) for n, _, _ in pics]
    with jobpool.executor(4, "tone", 500_000_000, initializer=framing.init) as pool:
        shapes = list(pool.map(framing.silhouette, tasks))
    with jobpool.acquire("tone", 600_000_000):
        aspects = np.array([c.shape[1] / c.shape[0] for c, _, _ in shapes])
        fits = {}
        for fold in range(5):
            train = np.flatnonzero(folds != fold)
            records = [pics[i] for i in train]
            boxes = framing.training_boxes(records, [stats[n][1] for n, _, _ in records], aspects[train])
            fits[fold] = framing.theil_sen(aspects[train], boxes[:, [0, 2, 3]])
        return fits


def survey():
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
    folds, _, _ = split(names)
    archive = g.game_paths.vanilla(None)
    fits = framing_fits(pics, stats, archive, folds)
    masks = framing.glyph_masks(names, stats)
    tasks = [(archive, stats[n][0], masks[i], fits[folds[i]]) for i, n in enumerate(names)]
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
            for mode, values in zip(("vanilla", "studio"), pair, strict=True):
                for i, row in enumerate(values, 1):
                    valid = row[np.isfinite(row)]
                    if len(valid):
                        writer.writerow([name, mode, i, len(valid), valid.mean(), *np.percentile(valid, [50, 90, 100])])
    actual, studio = np.array(profiles).transpose(1, 0, 2, 3)
    for mode, values in (("vanilla", actual), ("studio", studio)):
        print(mode, "median picture peak", np.median(np.nanmax(values, axis=(1, 2))))
        for d in (1, 2, 4, 8, 12, 16):
            row = values[:, d - 1]
            ok = np.isfinite(row).any(axis=1)
            print(d, ok.sum(), "pictures, mean alpha", np.nanmean(row[ok], axis=1).mean())
    paired = np.isfinite(studio) & np.isfinite(actual)
    if not paired.any(axis=(1, 2)).all():
        raise ValueError("missing paired shadow profile")
    control = median_profiles(actual, split(names)[0])
    losses = (np.abs(studio - actual), actual, np.abs(control - actual))
    return np.column_stack([np.nanmean(np.where(paired, d, np.nan), axis=(1, 2)) for d in losses])


def report(names, scores, shadows):
    folds, holdout, unseen = split(names)
    with (OUT / "errors.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "picture",
                "fold",
                "held_out",
                "unseen_prefix",
                "mode",
                "rgb",
                "tone",
                *g.TONE_KEYS,
                "pixels",
                "shadow",
                "no_shadow",
                "median_profile",
            ]
        )
        for i, name in enumerate(names):
            for mode, rows in scores.items():
                writer.writerow([name, folds[i], holdout[i], unseen[i], mode, *rows[i], *shadows[i]])
    for label, subset in (("all", np.ones(len(names), bool)), ("held out", holdout), ("unseen prefixes", unseen)):
        for f in range(5):
            sel = subset & (folds == f)
            print(label, f, sel.sum(), {k: np.round(v[sel, :2].mean(axis=0), 5).tolist() for k, v in scores.items()})
        print(label, subset.sum(), "RGB tone", *g.TONE_KEYS, "pixels")
        for mode, rows in scores.items():
            wins = np.sum(scores["studio"][subset, :2] < rows[subset, :2], axis=0)
            print(mode, rows[subset].mean(axis=0).round(5), "studio wins", wins)
        wins = np.sum(shadows[subset, :1] < shadows[subset, 1:], axis=0)
        print("shadow / absent / median", shadows[subset].mean(axis=0), "wins", wins)


def evaluate(pics):
    backdrop, _ = g.vanilla_backdrop_with_coverage(cache_dir=OUT, fill_unknown=True)
    with jobpool.acquire("tone", 600_000_000):
        rows, profiles, missing = [], [], Counter()
        for name, _, rgba in pics:
            with np.load(OUT / f"{name}.npz") as data:
                images = {mode: data[mode] for mode in ("studio", "day_lit", "albedo")}
                missing.update(data["missing"].tolist())
            rows.append(errors(rgba, images, backdrop))
            profiles.append((profile(rgba[..., 3]), profile(images["studio"][..., 3])))
        names = [n for n, _, _ in pics]
        scores = {mode: np.array([r[mode] for r in rows]) for mode in rows[0]}
        print("pictures with textureless classes", missing)
        report(names, scores, shadow_scores(names, profiles))


if __name__ == "__main__":
    evaluate(survey())
