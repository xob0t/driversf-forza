"""Measure the rear charts from #315 in port_batch builds, in UV texels per metre.

    uv run python tools/re/engine_charts.py out/before out/after

Compare the same mesh at the clean exterior and full entry's nearest mask.
This measures picture mapping, independent of the glass above the picture.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from dsfforza.build import gentle, jobpool, port_batch
from dsfforza.convert import forza_materials as fm
from dsfforza.convert import trim_art
from dsfforza.game import car_render
from dsfforza.harness import render_compare

CARS = ("FOR_GT_05", "LAM_Murcielago_05", "LAM_Gallardo_05", "PAG_ZondaR_10")


def texel_area(p):
    x, y = p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]
    return np.abs(x[:, 0] * y[:, 1] - x[:, 1] * y[:, 0]) / 2


def charts(pair, mid_z):
    ref = pair.ref
    for index, origin in enumerate(pair.ref_origin):
        frame = (origin.section, origin.technique) == ("body", "frame")
        if not frame and not (origin.section in {"winga", "exhausta"} and origin.technique == "misc"):
            continue
        ids = np.flatnonzero((ref.tag == index) & (ref.pos[:, :, 2].mean(1) < mid_z))
        if not len(ids):
            continue
        if frame:
            # Weld by exact position and UV, as in the legacy classifier.
            pool = [
                SimpleNamespace(position=p, uv0=u)
                for p, u in zip(ref.pos[ids].reshape(-1, 3), ref.uv[ids].reshape(-1, 2), strict=True)
            ]
            parts = trim_art.uv_charts(pool, np.arange(len(pool)).reshape(-1, 3).tolist())
            ids = ids[max(parts, key=lambda indices, ids=ids: texel_area(ref.uv[ids[indices]]).sum())]
        yield origin.section, ids


def match(pair, ids):
    """One destination per source, taking the closest centroid on duplicate matches."""
    selected = []
    for i in ids:
        candidates = np.flatnonzero(pair.ours_src == i)
        if len(candidates):
            delta = pair.ours.pos[candidates].mean(1) - pair.ref.pos[i].mean(0)
            selected.append(candidates[np.argmin(np.linalg.norm(delta, axis=1))])
    return np.asarray(selected, dtype=int)


def measure(pair, selected, size):
    ref, out = pair.ref, pair.ours
    src = pair.ours_src[selected]
    p = ref.pos[src]
    area = np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1) / 2
    source = texel_area(ref.uv[src] * size)
    dest = np.zeros(len(src))
    alpha = []
    for m in np.unique(out.mat[selected]):
        mask = out.mat[selected] == m
        mat = out.materials[m]
        if mat.texture is None or "GLOBAL_" in mat.name:
            continue  # shared trim swatches carry no picture
        uv = out.uv[selected[mask]]
        dest[mask] = texel_area(uv * mat.texture.shape[:2][::-1])
        if "FORZA_Decal_frame" in mat.name:
            tex = ref.materials[ref.mat[src[mask][0]]].texture
            if tex is not None:
                a = car_render._sample(tex, ref.uv[src[mask]].mean(1))[:, 3]
                b = car_render._sample(mat.texture, uv.mean(1))[:, 3]
                alpha.extend(zip(a.tolist(), b.tolist(), strict=True))
    mapped = area[dest > 0].sum()
    return {
        "matched": len(src),
        "area": round(float(area.sum()), 4),
        "mapped": int((dest > 0).sum()),
        "coverage": round(float(mapped / area.sum()), 4),
        "source": round(float(np.sqrt(source.sum() / area.sum())), 1),
        "effective": round(float(np.sqrt(dest.sum() / area.sum())), 1),
        "mapped_only": round(float(np.sqrt(dest.sum() / mapped)), 1) if mapped else None,
        "frame_alpha_ranges": [(min(c), max(c)) for c in zip(*alpha, strict=True)],
        "alpha_max_error": max((abs(a - b) for a, b in alpha), default=None),
    }


def report(build, name, entry):
    record = json.loads((build / "work" / (name + ".json")).read_bytes())
    pair = render_compare.build_pair(build / "dngvehicles.sp", None, record["spool_id"], name, record, entry)
    w, h, _ = fm.AtlasCache(Path(record["entry"]["cache"])).get(fm.NODAMAGE)
    for section, ids in charts(pair, record["entry"]["placement"]["mid_z"]):
        selected = match(pair, ids)
        if len(selected):
            print(build, name, entry, section, len(ids), json.dumps(measure(pair, selected, (w, h))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("builds", type=Path, nargs="+")
    gentle.set_priority(gentle.IDLE)
    with jobpool.acquire("engine chart density", port_batch.COMPARE_RAM, log=print):
        for path in parser.parse_args().builds:
            for car in CARS:
                for kind in ("exterior", "full"):
                    report(path, car, kind)
