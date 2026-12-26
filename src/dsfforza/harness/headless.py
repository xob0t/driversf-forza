"""Render a DSF clean exterior offscreen in a paintprobe ClearDay scenario.

Build the Direct3D 9 helper with tools/headless/build.ps1. Supply a merged archive
and the capture folder containing paintprobe.log and the per-frame inputs.
--compare additionally reads the VM's scene and final back buffer as references.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image

from dsfforza import REPO
from dsfforza.build import jobpool, port_batch
from dsfforza.convert import paint
from dsfforza.harness import headless_gpu as gpu
from dsfforza.harness import headless_scene as scene
from dsfforza.harness import render_compare


def references(folder: Path, frame: int, size: tuple[int, int]):
    """paintprobe writes bottom-up RGB PFM and the window-sized, centred BMP (paint-re.md, The probe)."""
    w, h = size
    with (folder / f"f{frame:06d}-scene.pfm").open("rb") as f:
        if f.readline().strip() != b"PF" or tuple(map(int, f.readline().split())) != size or float(f.readline()) != -1:
            raise ValueError("expected matching little-endian scene PFM")
        hdr = np.frombuffer(f.read(), "<f4").reshape(h, w, 3)[::-1]
    with Image.open(folder / f"f{frame:06d}-final.bmp") as im:
        if im.width < w or im.height < h:
            raise ValueError("VM screenshot is smaller than the scene")
        x, y = (im.width - w) // 2, (im.height - h) // 2
        final = np.asarray(im.convert("RGB").crop((x, y, x + w, y + h)))
    return hdr, final


def errors(predicted, reference, mask):
    """Include every covered sample, including glints, glass, edges and in-world occlusion."""
    delta = np.abs(predicted[mask].astype(np.float64) - reference[mask])
    if not np.isfinite(delta).all():
        raise ValueError("nonfinite comparison")
    return {
        "mae": float(delta.mean()),
        "mae_rgb": delta.mean(axis=0).tolist(),
        "median": float(np.median(delta)),
        "p95": float(np.percentile(delta, 95)),
    }


def compare(out, folder, frame, hdr, rgb, mask):
    game, shot = references(folder, frame, (mask.shape[1], mask.shape[0]))
    y, x = np.nonzero(mask)
    crop = np.s_[y.min() : y.max() + 1, x.min() : x.max() + 1]
    diff = np.zeros_like(rgb)
    diff[mask] = np.abs(rgb[mask].astype(np.int16) - shot[mask])
    sheet = np.hstack([im[crop] for im in (shot, rgb, diff)])
    Image.fromarray(sheet).save(out / "comparison.jpg", quality=92)
    # Preserve the full field of view so a missing outlying part stays visible.
    Image.fromarray(np.hstack([shot, rgb])).save(out / "full.jpg", quality=92)
    return {"hdr": errors(hdr, game, mask), "srgb_255": errors(rgb, shot, mask)}


def run(args):
    out = args.out
    out.mkdir(exist_ok=True, parents=True)
    captures, la = scene.scenario(args.log or args.capture / "paintprobe.log", args.capture, args.frame)
    car = scene.exterior(args.archive, args.sid)
    size, textures, draws, report = scene.submit(car, captures, args.palette, paint_only=args.paint_only)
    if args.compare and report["unmatched"] and not args.allow_partial:
        raise ValueError(
            f"unmatched exterior submodels {report['unmatched']}, use --allow-partial for a diagnostic score"
        )
    hdr, mask = gpu.render(args.renderer, out, size, textures, draws)
    rgb = np.zeros(hdr.shape, np.uint8)
    rgb[mask] = np.rint(paint.screen(hdr[mask], la) * 255).astype(np.uint8)
    report.update(
        frame=args.frame,
        spool_id=args.sid,
        palette=args.palette,
        paint_only=args.paint_only,
        size=size,
        la=la,
        grade=paint.grade_source(),
        covered=int(mask.sum()),
    )
    Image.fromarray(rgb).save(out / "render.png")
    Image.fromarray(mask).save(out / "coverage.png")
    np.save(out / "hdr.npy", hdr)
    if args.compare:
        report["comparison"] = compare(out, args.capture, args.frame, hdr, rgb, mask)
    (out / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(f"{len(draws)} draws, {len(report['unmatched'])} unmatched submodels, {mask.sum()} covered pixels")
    if args.compare:
        replacements = sum(d["runtime_vs"] != d["archive_vs"] for d in report["submitted"])
        print(
            f"{len(report['other_scene_draws'])} other scene draws, {replacements} runtime vertex shader replacements, grade={report['grade']}"
        )
        if report["unmatched"]:
            print("WARNING: partial submission. Missing geometry outside coverage is not scored.")
        if report["grade"] != "game":
            print("WARNING: approximate colour grade. Set DSF_GAME_DIR for ClearDay's LUT.")
        print(json.dumps(report["comparison"], indent=2))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--archive", type=Path, required=True)
    ap.add_argument("--sid", type=int, required=True, help="base spool ID")
    ap.add_argument("--capture", type=Path, required=True)
    ap.add_argument("--log", type=Path, help="default: paintprobe.log in capture directory")
    ap.add_argument("--frame", type=int, required=True)
    ap.add_argument("--palette", type=int, help="override live body and decal paint from the archive (zero based)")
    ap.add_argument(
        "--paint-only",
        action="store_true",
        help="transfer the captured GPCH 26 pose to another car (requires --palette)",
    )
    ap.add_argument("--compare", action="store_true", help="score against this frame's VM HDR and screenshot")
    ap.add_argument("--allow-partial", action="store_true", help="also score frames with unmatched exterior ranges")
    ap.add_argument("--renderer", type=Path, default=REPO / "out/headless/render.exe")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    if not args.renderer.is_file():
        ap.error(f"{args.renderer} missing, run tools/headless/build.ps1")
    if args.paint_only and (args.palette is None or args.compare):
        ap.error("paint transfer requires --palette and cannot score against the donor car")
    render_compare.idle_priority()
    with jobpool.acquire("headless", port_batch.COMPARE_RAM, log=print):
        run(args)
