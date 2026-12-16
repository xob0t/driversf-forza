"""Isolated sky-rule roster survey of the wheel blur disc against the spinning rim it stands for
(#407; research/forza-lamps-blur-re.md 2.4, research/wheels.md "Speed blur").

For each cached car (out/cache/<game>/<car>), offline, as the converter draws the front wheel
part at the exterior LOD:

- the rim: the wheel model's drawn non-tyre subsections plus the front brake rotor
  (brake_rotor_section at the axle's fit), its albedo as the build draws it
  (Texturing.wheel_albedo: the wheel atlas after _wheel_paint_scale, the rotor's swatches), its
  baked sky (wheel_skies with the car's own arches at Forza's static pose, as conversion does;
  split-axle detection is approximated here by `fits["front"] != fits["rear"]` rather than the
  converter's host and tyre-size thresholds in `split_rear_wheel`);
- on 64 rings x 180 angles the front-most surface (face_raster): M(r) = mean luminance,
  S(r) = mean of sky x luminance (the ambient term of the spinning rim; gaps draw nothing);
- the disc: one reconstructed per-ring albedo ramp (wheel_blur_ramp's red, quantised to 8 bits,
  decoded, times lum(C)) evaluated with the old constant sky (WHEEL_BLUR_SKY 0.9) vs the new
  per-ring sky (wheel_blur_skies at the disc's ring radii, linear between them). Because both
  sides share the new albedo ramp, `before` vs `after` isolates the sky change alone (it does
  not model master's old Forza UV0 picture map or the 9 previously omitted tiling-rim swatches;
  full end-to-end archive comparisons use `tools/re/dsf_blur.py`).

Ratios, area-weighted over the rings the rim covers: `albedo` = disc / M, `before` (sky 0.9) and
`after` (per-ring sky) = sky x disc / S. Also logs master's Forza planar picture map clamping and
slot use.

    uv run python tools/re/blur_sky_survey.py [--car NAME ...] [--jobs N] [--out out/blur-survey]

Each worker holds a job pool slot (jobpool.executor); gentle.apply() makes the run Idle.
Writes <out>/survey.jsonl and prints a summary.
"""

from __future__ import annotations

import argparse
import json
import math
import traceback
from pathlib import Path

import numpy as np

from dsfforza import REPO

RINGS, ANGLES = 64, 180
OLD_SKY = 0.9  # the WHEEL_BLUR_SKY master shipped (fitted, #407)
RAM = 600_000_000


def _old_picture_map(sections):
    """master's blur_picture_map: Forza's planar map of its picture fitted to blur_rim, or None."""
    subs = sorted(
        ((s, sub) for s in sections for sub in s.subsections if sub.lod > 0 and sub.material.lower() == "blur_rim"),
        key=lambda item: item[1].lod,
    )
    for section, sub in subs:
        pool = section.vertices_for(sub)
        ids = sorted({i for t in sub.triangles() for i in t})
        if len(ids) < 3:
            continue
        xo, xs, yo, ys = sub.uv_transform[:4]
        a = np.array([(1.0, pool[i].position[1], pool[i].position[2]) for i in ids])
        uv = np.array([(pool[i].uv0[0] * xs + xo, pool[i].uv0[1] * ys + yo) for i in ids])
        cu = np.linalg.lstsq(a, uv[:, 0], rcond=None)[0]
        cv = np.linalg.lstsq(a, uv[:, 1], rcond=None)[0]
        rms = float(np.sqrt(((a @ cu - uv[:, 0]) ** 2 + (a @ cv - uv[:, 1]) ** 2).mean()))
        if rms <= 0.01 and abs(cu[1] * cv[2] - cu[2] * cv[1]) > 1.0:
            return cu, cv
    return None


def survey_one(folder: Path) -> dict:
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.convert import forza_materials as fm
    from dsfforza.convert.dsf_common import Placement
    from dsfforza.convert.forza2dsf import wheels as fw
    from dsfforza.convert.forza2dsf.car import cached_gamedb, car_dims, load_car

    name = folder.name
    row = {"car": name, "game": folder.parent.name, "status": "ok"}
    car = load_car(folder, name)
    gamedb = cached_gamedb(folder)
    dims = car_dims(car, gamedb)
    fits = fw.axle_fits(dims.radius, dims.tyre_width, fw.axle_tyres(car.name, [gamedb] if gamedb else []))
    lod = fw.wheel_lod(car.wheel, 1)
    lods = {fw.wheel_lod(car.wheel, x) for x in (1, 3, 4, 5)}
    disc = fw.wheel_blur_section(car.wheel, lods, dims.tyre_centre)
    if disc is None:
        row["status"] = "no disc"
        return row
    split = fits["front"] != fits["rear"]
    front_fit = (*fits["front"], *dims.tyre_centre)
    rear_fit = fits["rear"] if split else fits["front"]
    # conversion's hubs at Forza's static pose (any host hub height and axle midpoint: the
    # body is placed on them)
    hub_y, axle_mid = 0.3, 0.0
    front_radius, front_width = dims.radius * fits["front"][1], dims.tyre_width * fits["front"][0]
    place = Placement(dy=hub_y - front_radius + dims.ride_height, dz=axle_mid + dims.mid_z)
    half_track = (dims.track_outer - front_width) / 2
    rear_half = ((dims.rear_track_outer or dims.track_outer) - dims.tyre_width * rear_fit[0]) / 2
    rear_hub_y = hub_y + dims.radius * rear_fit[1] - front_radius
    arches = fw.wheel_arches(
        car.body,
        place,
        (half_track, hub_y, axle_mid + dims.wheelbase / 2),
        (rear_half, rear_hub_y, axle_mid - dims.wheelbase / 2),
    )["front" if split else "both"]
    rotor = fw.brake_rotor_section(car.rotors["front"], lod, front_fit) if car.rotors.get("front") else None
    rims = [*car.wheel, rotor] if rotor is not None else list(car.wheel)
    t = dm.Texturing(folder, rotor_fits={"front": front_fit, "rear": (*rear_fit, *dims.tyre_centre)})
    t.plan([], lods, wheels=([*car.wheel, disc], lods), wheel_blur=True)
    if not t.wheel_texture() or t.wheel_blur_tint is None:
        row["status"] = "shared disc (no wheel texture)"
        return row
    skies = fw.wheel_skies(rims, lod, front_fit, arches=arches)

    def drawn(_s, sub) -> bool:  # what add_geometry draws of the wheel with the atlas, the disc aside
        return not fw.is_blur_disc(sub) and fm.classify_wheel(sub.material)[0] in (fm.TEXTURED, fm.TYRE)

    face, owner = [], []
    for s in rims:
        for sub in s.subsections:
            if sub.lod != lod or not drawn(s, sub) or fw.wheel_role(sub.material) == "tyre":
                continue
            fn = t.wheel_albedo(s, sub)
            if fn is None:
                continue
            pool = s.vertices_for(sub)
            for k, tri in enumerate(sub.triangles()):
                face.append(([pool[i].position for i in tri], [skies.get((id(pool), i), np.nan) for i in tri]))
                owner.append((fn, k))
    sub_disc = next(sub for sub in disc.subsections if sub.lod == lod)
    pool = disc.lod_vertices
    ids = sorted({i for tri in sub_disc.triangles() for i in tri})
    yz = np.array([pool[i].position[1:] for i in ids])
    centre = yz.mean(0)
    edge = float(np.hypot(*(yz - centre).T).max())
    rr = (np.arange(RINGS) + 0.5) / RINGS * edge
    index, w = fw.face_raster([f[0] for f in face], centre, rr, ANGLES)
    sky = np.array([f[1] for f in face])
    covered = index >= 0
    ti = np.where(covered, index, 0)
    ao = np.nan_to_num((w * sky[ti]).sum(-1))
    lum = np.zeros(index.shape)
    for tri in np.unique(index[covered]):
        sel = index == tri
        fn, k = owner[tri]
        lum[sel] = np.asarray(fn(k, w[sel])) @ dm._LUMA
    m = lum.mean(1)  # M(r), gaps 0
    s_rim = (ao * lum).mean(1)  # the spinning rim's ambient term
    tint = np.array(t.wheel_blur_tint)
    lum_c = float(tint @ dm._LUMA)
    level = m / max(lum_c, 1e-12)
    texel = np.rint(dm._srgb_encode(level) * 255) / 255
    disc_alb = dm._srgb_decode(texel) * lum_c
    # the disc's sky: wheel_blur_skies at its ring radii, linear between them
    out = fw.wheel_blur_skies(
        [*rims, disc],
        lod,
        lambda at: skies if at == lod else fw.wheel_skies(rims, at, front_fit, arches=arches),
        drawn,
        albedo=t.wheel_albedo,
    )
    vr = {round(float(np.hypot(*(np.array(pool[i].position[1:]) - centre))), 6): v for (_, i), v in out.items()}
    radii = np.array(sorted(vr))
    disc_sky = np.interp(rr, radii, [vr[r] for r in radii])
    area = rr * (rr[1] - rr[0])
    on = m > 0
    if not on.any():
        row["status"] = "black rim"
        return row
    a = area[on]
    row.update(
        albedo=float((disc_alb[on] * a).sum() / (m[on] * a).sum()),
        before=float((OLD_SKY * disc_alb[on] * a).sum() / max((s_rim[on] * a).sum(), 1e-12)),
        after=float((disc_sky[on] * disc_alb[on] * a).sum() / max((s_rim[on] * a).sum(), 1e-12)),
        # ring by ring: the area-weighted share of the rim's ambient term the disc misses or adds
        ring_err_before=float((abs(OLD_SKY * disc_alb - s_rim) * area).sum() / max((s_rim * area).sum(), 1e-12)),
        ring_err_after=float((abs(disc_sky * disc_alb - s_rim) * area).sum() / max((s_rim * area).sum(), 1e-12)),
        rim_lum=float((m * area).sum() / area.sum()),
        rim_sky=float(ao[covered].mean()) if covered.any() else 0.0,
        disc_sky=[round(float(vr[r]), 4) for r in radii],
        disc_radii=[round(float(r), 4) for r in radii],
        tint=[round(float(c), 3) for c in tint],
        clipped=float(level.max()),
        split=split,
        rotor=rotor is not None,
    )
    picture = _old_picture_map(car.wheel)
    if picture is not None:
        cu, cv = picture
        uv = np.array(
            [
                (
                    cu[0] + cu[1] * v.position[1] + cu[2] * v.position[2],
                    cv[0] + cv[1] * v.position[1] + cv[2] * v.position[2],
                )
                for v in pool
            ]
        )
        row["old_clamped"] = bool(((uv < 0) | (uv > 1)).any())
        row["old_slot_radius"] = float(edge * math.sqrt(abs(cu[1] * cv[2] - cu[2] * cv[1])))
    else:
        row["old_clamped"] = None
    return row


def _task(folder: str) -> dict:
    try:
        return survey_one(Path(folder))
    except Exception as error:  # noqa: BLE001 - one car's failure is a row of the survey
        return {
            "car": Path(folder).name,
            "status": "fail",
            "cause": f"{type(error).__name__}: {error}"[:200],
            "trace": traceback.format_exc()[-600:],
        }


def _idle() -> None:
    from dsfforza.build import gentle

    gentle.set_idle()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cache", type=Path, default=REPO / "out" / "cache")
    parser.add_argument("--out", type=Path, default=REPO / "out" / "blur-survey")
    parser.add_argument("--car", action="append", default=[])
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args(argv)
    from dsfforza.build import gentle, jobpool

    gentle.apply()
    gentle.set_idle()
    folders = sorted(
        str(d)
        for game in ("fh1", "fm4")
        for d in (args.cache / game).iterdir()
        if d.is_dir()
        and (d / f"{d.name}.carbin").exists()
        and (not args.car or d.name.lower() in {c.lower() for c in args.car})
    )
    args.out.mkdir(parents=True, exist_ok=True)
    rows = []
    with (
        jobpool.executor(min(args.jobs, len(folders)), "blur_sky_survey", RAM, initializer=_idle) as pool,
        (args.out / "survey.jsonl").open("w", encoding="utf-8") as fh,
    ):
        for n, row in enumerate(pool.map(_task, folders)):
            rows.append(row)
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            tail = f"{row['before']:.3f} -> {row['after']:.3f}" if "after" in row else row.get("cause", "")
            print(f"{n + 1}/{len(folders)} {row['car']} {row['status']} {tail}", flush=True)
    ok = [r for r in rows if r["status"] == "ok"]
    print(f"\n{len(ok)} of {len(rows)} measured")
    for key in ("albedo", "before", "after", "rim_sky"):
        v = np.array([r[key] for r in ok])
        if len(v):
            print(
                f"{key:8} p10 {np.percentile(v, 10):.3f} p25 {np.percentile(v, 25):.3f} median {np.median(v):.3f} "
                f"p75 {np.percentile(v, 75):.3f} p90 {np.percentile(v, 90):.3f}"
            )


if __name__ == "__main__":
    main()
