"""Garage framing, #551. Run with uv run python tools/re/garage_framing_heldout.py."""

from __future__ import annotations

import csv
from collections import defaultdict

import numpy as np

from dsfforza import REPO
from dsfforza.build import gentle, jobpool
from dsfforza.game import car_render as cr
from dsfforza.game import gui_assets as g

OUT = REPO / "out" / "framing"
OLD = (100, 14, 498, 244)


def silhouette(task):
    archive, sid = task
    scene = cr.load_silhouette(archive, sid)
    width = g.RENDER_SIZE[0]
    mask = cr.coverage(scene, cr.VANILLA_CAMERA, width, width)
    x, y, r, b = g._mask_box(mask)
    dims = np.ptp(scene.pos.reshape(-1, 3), axis=0)
    # The old view was 1000 x 560, centred on the same projected point.
    return mask[y:b, x:r], float(dims[2]), b > (width + 560) // 2


def training_boxes(pics, makers, aspects):
    # Rebuild the DXT5 anchors solely from training pictures. No backdrop-v3
    # pixels (recovered from the full set) enter any framing fit.
    ref, known = g._multi_maker_dxt5_ref([dds for _, dds, _ in pics], makers)
    x, y, r, b = g.PANEL
    outside = np.ones(known.shape, bool)
    outside[y:b, x:r] = False
    boxes = []
    for (_, _, rgba), aspect in zip(pics, aspects, strict=True):
        diff = np.abs(rgba[..., :3] - ref).sum(axis=2)
        mask = (rgba[..., 3] >= 200) & (outside | (known & (diff > 40)))
        mask[:, : g.FIT_LEFT] = False
        boxes.append(bounds(mask, aspect))
    return np.array(boxes)


def bounds(mask, aspect):
    _, y, r, b = g._mask_box(mask)
    h = b - y
    return h, round(h * aspect), r, b, y


def init():
    gentle.set_idle()
    g.one_blas_thread()


def theil_sen(x, targets):
    """Median pairwise slope (distinct x only), then median residual."""
    i, j = np.triu_indices(len(x), 1)
    ok = x[i] != x[j]
    i, j = i[ok], j[ok]
    slope = np.median((targets[j] - targets[i]) / (x[j] - x[i])[:, None], axis=0)
    intercept = np.median(targets - x[:, None] * slope, axis=0)
    return np.column_stack((intercept, slope)).round(8)


def glyph_masks(names, stats):
    sheet, records = g.glyph_images()
    masks = []
    for name in names:
        layer = g.Image(*g.PICTURE_SIZE)
        for code, kind, (x, y) in zip(stats[name][1:], ("badge", "plate"), (g.BADGE_CELL, g.PLATE_CELL), strict=True):
            glyph = g.vanilla_glyph(sheet, records, code, kind)
            if glyph:
                dx, dy = g.glyph_offset(glyph)
                layer.paste(glyph, x + dx, y + dy)
        masks.append(layer.array()[..., 3] > 0)
    return masks


def fit(aspects, lengths, boxes):
    frame = theil_sen(aspects, boxes[:, [0, 2, 3]])
    length = theil_sen(lengths, boxes[:, [0]])[0]
    return np.rint(np.median(boxes, axis=0)).astype(int), frame, length


def predictions(fitted, mask, length, ink):
    """Yield width, height, left and top on the same uncropped silhouette."""
    median, frame, line = fitted
    h, w, r, b, _ = map(int, median)
    sh, sw = mask.shape

    def place(height, width, right, bottom):
        scale = min(height / sh, width / sw)
        ph, pw = round(sh * scale), round(sw * scale)
        return pw, ph, right - pw, bottom - ph

    x0, y0, x1, y1 = OLD
    yield "Old box", place(y1 - y0, x1 - x0, x1, y1)
    yield "Median box", place(h, w, r, b)
    yield "Median height", place(h, r, r, b)
    yield "Length", place(min(b, round(line[0] + length * line[1])), r, r, b)
    yield "Aspect", g._picture_fit(mask, (0, 0, sw, sh), np.zeros_like(ink), frame)
    yield "Aspect + clearance", g._picture_fit(mask, (0, 0, sw, sh), ink, frame)


def score(shapes, masks, inks, folds, fits):
    results = defaultdict(list)
    for i, (mask, length, _) in enumerate(shapes):
        for rule, (w, h, x, y) in predictions(fits[folds[i]], mask, length, inks[i]):
            placed = np.zeros_like(masks[i])
            placed[y : y + h, x : x + w] = g._rescale(mask, w, h)
            hits = np.any(placed & inks[i])
            a, b = placed[:, g.FIT_LEFT :], masks[i][:, g.FIT_LEFT :]
            iou = np.count_nonzero(a & b) / np.count_nonzero(a | b)
            results[rule].append((h, w, x + w, y + h, y, iou, int(hits)))
    return results


def report(names, folds, actual, results):
    keys = ["height", "width", "right", "bottom", "top"]
    with (OUT / "frames.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["picture", "fold", "rule", *keys, "iou", "overlap"])
        for i, name in enumerate(names):
            writer.writerow([name, folds[i], "observed", *actual[i], "", ""])
            for rule, rows in results.items():
                writer.writerow([name, folds[i], rule, *rows[i]])
    for rule, rows in results.items():
        data = np.array(rows)
        errors = np.abs(data[:, :5] - actual)
        fields = []
        for v in errors.T:
            fields.append(
                f"{np.median(v):g}/{v.mean():.2f} ({100 * np.mean(v <= 5):.1f}/{100 * np.mean(v <= 10):.1f}%)"
            )
        print(
            "|",
            rule,
            "|",
            " | ".join(fields),
            f"| {np.median(data[:, 5]):.4f}/{data[:, 5].mean():.4f} | {int(data[:, 6].sum())} |",
        )
        print("height within 5 and 10", np.sum(errors[:, 0] <= 5), np.sum(errors[:, 0] <= 10))


def validate(pics, stats, shapes, backdrop):
    names = [p[0] for p in pics]
    masks = [g.vanilla_car_mask(g.Image.from_array(a), backdrop) for _, _, a in pics]
    aspects = np.array([c.shape[1] / c.shape[0] for c, _, _ in shapes])
    lengths = np.array([length for _, length, _ in shapes])
    actual = np.array([bounds(m, a) for m, a in zip(masks, aspects, strict=True)])
    print("actual p10/50/90", np.percentile(actual, [10, 50, 90], axis=0))
    print("old render bottom cropped", sum(cut for _, _, cut in shapes))
    print("implied left < 0", [names[i] for i in np.flatnonzero(actual[:, 1] > actual[:, 2])])
    # Hold out whole Picture1 prefixes, including every unlicensed_* together.
    groups = np.array([n.split("_")[0] for n in names])
    folds = np.unique(groups, return_inverse=True)[1] % 5
    print("groups", len(set(groups)), "fold sizes", np.bincount(folds))
    fits = {}
    for fold in range(5):
        train = np.flatnonzero(folds != fold)
        boxes = training_boxes([pics[i] for i in train], [stats[names[i]][1] for i in train], aspects[train])
        fits[fold] = fit(aspects[train], lengths[train], boxes)
    results = score(shapes, masks, glyph_masks(names, stats), folds, fits)
    report(names, folds, actual, results)
    if any(row[-1] for row in results["Aspect + clearance"]):
        raise ValueError("fitted silhouette intersects a glyph")
    boxes = training_boxes(pics, [stats[n][1] for n in names], aspects)
    delta = boxes - actual
    print("anchor measurement differences", np.count_nonzero(delta, axis=0), np.max(abs(delta), axis=0))
    print("largest height difference", names[np.argmax(abs(delta[:, 0]))])
    median, frame, _ = fit(aspects, lengths, boxes)
    print("full fit", median, frame)
    if not np.array_equal(frame, g.CAR_FRAME):
        raise ValueError("CAR_FRAME differs from the full fit")


def main():
    init()
    backdrop, _ = g.vanilla_backdrop_with_coverage(cache_dir=OUT, fill_unknown=True)
    stats = {}
    for sid, f in sorted(g.vanilla_stats().items()):
        stats.setdefault(f["Picture1"], (sid, int(f["Manufacturer"]), int(f["Model"])))
    pics = g._vanilla_picture_records(g.vanilla_file("Install/gui.sp"))
    if len(pics) != 142:
        raise ValueError(f"expected 142 vanilla pictures, found {len(pics)}")
    archive = g.game_paths.vanilla(None)
    with jobpool.executor(4, "framing", 500_000_000, initializer=init) as pool:
        shapes = list(pool.map(silhouette, [(archive, stats[n][0]) for n, _, _ in pics]))
    with jobpool.acquire("framing", 600_000_000):
        validate(pics, stats, shapes, backdrop)


if __name__ == "__main__":
    main()
