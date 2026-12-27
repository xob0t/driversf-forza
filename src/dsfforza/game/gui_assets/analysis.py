"""Measure garage camera, tone and glyph layout."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from dsfforza.formats import chnk
from dsfforza.formats import dds as dds_fmt
from dsfforza.game import game_paths

from .backdrop import vanilla_backdrop, vanilla_picture_names
from .font import glyph_images
from .image import Image, _mask_box, _rescale
from .layout import BADGE_BOX, LAYOUT_MATCH, PANEL, match_glyph
from .sources import ForzaUI, forza_car_image
from .strings import forza_car_id, vanilla_stats
from .tables import find_picture, vanilla_file

# --- the camera of the vanilla pictures and of FH1's thumbnails (`gui_assets camera`) ---------

FIT_LEFT = 135  # vanilla pictures: the logo and name left of this, not the car


def vanilla_car_mask(picture: Image, backdrop: Image):
    """(256, 512) bool: where a vanilla picture shows its car (opaque, and outside the
    backdrop panel or unlike the backdrop)."""
    a = picture.array().astype(int)
    yy, xx = np.mgrid[0 : picture.h, 0 : picture.w]
    outside = (xx < PANEL[0]) | (yy < PANEL[1]) | (xx >= PANEL[2]) | (yy >= PANEL[3])
    diff = np.abs(a[..., :3] - backdrop.array()[..., :3].astype(int)).sum(axis=2)
    mask = (a[..., 3] >= 200) & (outside | (diff > 40))
    mask[:, :FIT_LEFT] = False
    return mask


TONE_KEYS = ("V10", "V50", "V90", "V99", "S25", "S50", "S75", "white")


def picture_tone(picture: Image, backdrop: Image) -> dict[str, float]:
    """Tone of a garage picture's car (vanilla_car_mask): percentiles of the HSV
    value (V) and saturation (S), and the share of white highlight pixels (value
    over 0.8, saturation under 0.25). What car_render's tone is calibrated on
    (research/gui-assets.md, "Tone")."""
    mask = vanilla_car_mask(picture, backdrop)
    px = picture.array()[..., :3][mask].astype(np.float64) / 255
    if not len(px):
        return dict.fromkeys(TONE_KEYS, 0.0)
    mx, mn = px.max(axis=1), px.min(axis=1)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0)
    out = {f"V{p}": float(np.percentile(mx, p)) for p in (10, 50, 90, 99)}
    out.update({f"S{p}": float(np.percentile(sat, p)) for p in (25, 50, 75)})
    out["white"] = float(((mx > 0.8) & (sat < 0.25)).mean())
    return out


def read_picture(gui: Path, name: str) -> Image | None:
    with gui.open("rb") as stream:
        dds = find_picture(stream, chnk.read_chunk(stream, 0), name)
    if dds is None:
        return None
    return Image(*dds_fmt.decode_dds(dds))


def _vanilla_score(target):
    """IoU right of FIT_LEFT of a coverage mask placed like the target: scaled to its
    height, aligned on its right and bottom edges."""
    _, ty0, tx1, ty1 = _mask_box(target)

    def score(cov) -> float:
        box = _mask_box(cov)
        if box is None:
            return -1.0
        x0, y0, x1, y1 = box
        h = ty1 - ty0
        w = max(1, round((x1 - x0) * h / (y1 - y0)))
        placed = np.zeros_like(target)
        scaled = _rescale(cov[y0:y1, x0:x1], w, h)
        left = tx1 - w
        placed[ty0:ty1, max(0, left) : tx1] = scaled[:, max(0, -left) :]
        a, b = placed[:, FIT_LEFT:], target[:, FIT_LEFT:]
        return float((a & b).sum() / max(1, (a | b).sum()))

    return score


def _shape_score(target):
    """IoU of the two masks' boxes scaled to one size, less the log of their aspect
    ratios' mismatch (a thumbnail shows the whole car)."""
    x0, y0, x1, y1 = _mask_box(target)
    t = _rescale(target[y0:y1, x0:x1], 400, 200)
    aspect = (x1 - x0) / (y1 - y0)

    def score(cov) -> float:
        box = _mask_box(cov)
        if box is None:
            return -1.0
        c = _rescale(cov[box[1] : box[3], box[0] : box[2]], 400, 200)
        mismatch = abs(math.log((box[2] - box[0]) / (box[3] - box[1]) / aspect))
        return float((c & t).sum() / max(1, (c | t).sum())) - mismatch

    return score


def fit_cameras(manifest: Path | None = None, names: list[str] | None = None, log=print) -> list[dict]:
    """The camera of each vanilla picture (`names`, default all cars), fitted with
    renders of the vanilla car's silhouette; with `manifest`, the camera of each
    ported car's FH1 thumbnail instead, fitted with renders of the converted car."""
    import json

    from dsfforza.game import car_render

    out = []
    if manifest is None:
        archive = game_paths.vanilla(None)
        backdrop = vanilla_backdrop()
        spool = {}
        for sid, fields in vanilla_stats().items():
            spool.setdefault(str(fields.get("Picture1", "")).strip('"'), sid)
        with vanilla_file("Install/gui.sp").open("rb") as stream:
            root = chnk.read_chunk(stream, 0)
            jobs = []
            for name in names or vanilla_picture_names():
                dds = find_picture(stream, root, name)
                if dds is not None and name in spool:
                    jobs.append((name, spool[name], Image(*dds_fmt.decode_dds(dds))))
        for name, sid, picture in jobs:
            scene = car_render.load_scene(archive, sid, interior=False)
            score, cam = car_render.fit_camera(scene, _vanilla_score(vanilla_car_mask(picture, backdrop)))
            out.append({"car": name, "spool_id": sid, "score": score, **cam.__dict__})
            log(
                f"{name} (spool {sid}): IoU {score:.3f}, yaw {cam.yaw:.0f}, pitch {cam.pitch:.0f}, distance {cam.distance:.2f}"
            )
    else:
        archive = Path(manifest).with_suffix(".sp")
        ui = ForzaUI.of(None)
        for car in json.loads(Path(manifest).read_text())["cars"]:
            if names and car["media"] not in names:
                continue
            car_id = forza_car_id(car["media"])
            thumb = forza_car_image(ui, car_id) if car_id else None
            if thumb is None:
                continue
            scene = car_render.load_scene(archive, car["spool_id"], interior=False)
            score, cam = car_render.fit_camera(scene, _shape_score(thumb.array()[..., 3] > 128))
            out.append({"car": car["media"], "spool_id": car["spool_id"], "score": score, **cam.__dict__})
            log(
                f"{car['media']}: score {score:.3f}, yaw {cam.yaw:.0f}, pitch {cam.pitch:.0f}, distance {cam.distance:.2f}"
            )
        ui.close()
    if out:
        med = {k: float(np.median([o[k] for o in out])) for k in ("yaw", "pitch", "distance")}
        log(f"median of {len(out)}: yaw {med['yaw']:.1f}, pitch {med['pitch']:.1f}, distance {med['distance']:.2f}")
    return out


def measure_layout(names: list[str] | None = None, log=print) -> dict:
    """Where the vanilla pictures put their car's badge and plate glyphs (research/gui-assets.md,
    "Picture layout"): per picture the best 1:1 match of each glyph in the left strip and the
    cell corner it implies (the match less the record's offsets); the medians of the matches
    under LAYOUT_MATCH. And how well a badge box predicts the vanilla badges' sizes."""
    sheet, records = glyph_images()
    px = sheet.array()
    by_picture: dict[str, tuple[int, int]] = {}
    for _, f in sorted(vanilla_stats().items()):
        name = str(f.get("Picture1", "")).strip('"')
        if name and f.get("Manufacturer", "").isdigit() and f.get("Model", "").isdigit():
            by_picture.setdefault(name, (int(f["Manufacturer"]), int(f["Model"])))
    found: dict[str, list] = {"badge": [], "plate": []}
    with vanilla_file("Install/gui.sp").open("rb") as stream:
        root = chnk.read_chunk(stream, 0)
        for name in names or sorted(by_picture):
            dds = find_picture(stream, root, name) if name in by_picture else None
            if dds is None:
                continue
            w, h, data = dds_fmt.decode_dds(dds)
            picture = np.frombuffer(bytes(data), np.uint8).reshape(h, w, 4)
            for kind, code, region in zip(
                ("badge", "plate"), by_picture[name], ((0, 20, 150, 200), (0, 100, 150, 220))
            ):
                r = records.get(code)
                if r is None:
                    continue
                err, x, y = match_glyph(picture, px[r[2] : r[2] + r[4], r[1] : r[1] + r[3]], region)
                found[kind].append({"picture": name, "rms": err, "cell": (x - r[5], y - r[6])})
            log(
                f"{name}: "
                + ", ".join(f"{k} rms {v[-1]['rms']:.1f} cell {v[-1]['cell']}" for k, v in found.items() if v)
            )
    out: dict = {}
    for kind, rows in found.items():
        good = np.array([r["cell"] for r in rows if r["rms"] < LAYOUT_MATCH]).reshape(-1, 2)
        out[kind] = {"pictures": len(rows), "matched": len(good)}
        if len(good):
            out[kind]["cell"] = [float(v) for v in np.median(good, axis=0)]
            out[kind]["p10"] = [float(v) for v in np.percentile(good, 10, axis=0)]
            out[kind]["p90"] = [float(v) for v in np.percentile(good, 90, axis=0)]
    makers = sorted({c for c, _ in by_picture.values()} & set(records))
    wh = np.array([records[c][3:5] for c in makers], float)

    def predicts(bw: int, bh: int) -> int:
        s = np.minimum(bw / wh[:, 0], bh / wh[:, 1])
        return int((np.abs(wh * s[:, None] - wh).max(axis=1) <= 3).sum())

    narrow = wh[wh[:, 0] < 90]
    out["badges"] = {
        "count": len(wh),
        "wide (95 or more)": int((wh[:, 0] >= 95).sum()),
        "height of those under 90 wide, median": float(np.median(narrow[:, 1])) if len(narrow) else None,
        "BADGE_BOX within 3 px": predicts(*BADGE_BOX),
        "58 square within 3 px": predicts(58, 58),
    }
    return out
