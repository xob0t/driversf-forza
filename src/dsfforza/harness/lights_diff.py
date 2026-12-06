"""Lamp test report: which parts of the screen brighten per lamp phase.

Reads a run folder of `run-test.ps1 -Lights` (screenshots
lights-<id>-<k>a.png / b.png, one pair per phase, phases as logged by
dsfcars\\lightstest.lua in Driver.log) and writes, per car, a sheet with each
phase's screenshot (the brighter of the a/b pair, so a blinking indicator
counts) next to its brightening against the "off" phase of the same lighting
(day or dark), amplified. A lamp that works shows as a bright patch where it
sits; the per-phase score (mean brightening in the lower two thirds of the
screen, where the cars are) is printed and saved in lights-report.json.

    uv run dsff lights_diff %LOCALAPPDATA%/Temp/dsfforza-wsb/runs/<stamp> [--scale 4]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


def read_png(path: Path) -> tuple[int, int, bytearray]:
    """PNG as RGB bytes."""
    from PIL import Image

    with Image.open(path) as img:
        rgb = img.convert("RGB")
        return rgb.width, rgb.height, bytearray(rgb.tobytes())


def shrink(w: int, h: int, px: bytearray, scale: int) -> tuple[int, int, bytearray]:
    from PIL import Image

    W, H = w // scale, h // scale
    img = Image.frombytes("RGB", (w, h), bytes(px))
    if w != W * scale or h != H * scale:
        img = img.crop((0, 0, W * scale, H * scale))
    out = img.resize((W, H), Image.Resampling.BOX)
    return W, H, bytearray(out.tobytes())


def caption_rows(run: Path) -> int:
    """Rows of the caption strip run-test.ps1 puts below each probe shot (result.json "shotCaptionPx")."""
    try:
        return int(json.loads((run / "result.json").read_text(encoding="utf-8-sig")).get("shotCaptionPx") or 0)
    except (OSError, ValueError, AttributeError):
        return 0


def read_frame(path: Path, caption: int) -> tuple[int, int, bytearray]:
    """A shot without its caption strip: the game's frame only."""
    w, h, px = read_png(path)
    h -= caption
    return w, h, px[: w * h * 3]


def phase_names(run: Path) -> dict[tuple[int, int], str]:
    names = {}
    log = run / "Driver.log"
    if log.exists():
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.search(r"\[dsfforza\.lights\] id (\d+): phase (\d+) (.+)$", line)
            if m:
                names[(int(m.group(1)), int(m.group(2)))] = m.group(3).strip()
    return names


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", type=Path)
    parser.add_argument("--scale", type=int, default=4, help="shrink factor for the sheets")
    parser.add_argument("--gain", type=float, default=4.0, help="amplification of the brightening")
    args = parser.parse_args(argv)
    from dsfforza.formats import vehicle_mesh as vm

    names = phase_names(args.run)
    caption = caption_rows(args.run)
    shots: dict[int, dict[int, list[Path]]] = {}
    for p in sorted(args.run.glob("lights-*-*.png")):
        m = re.match(r"lights-(\d+)-(\d+)([ab])\.png", p.name)
        if m:
            shots.setdefault(int(m.group(1)), {}).setdefault(int(m.group(2)), []).append(p)
    report = {}
    for car, phases in sorted(shots.items()):
        frames = {}
        for k, files in sorted(phases.items()):
            imgs = [shrink(*read_frame(f, caption), args.scale) for f in files]
            # The brighter of the pair, per pixel (an indicator may be off in one).
            w, h, px = imgs[0]
            for _, _, other in imgs[1:]:
                px = bytearray(max(a, b) for a, b in zip(px, other))
            frames[k] = (w, h, px)
        total = len(frames)
        half = total // 2 if total % 2 == 0 and total > 2 else total
        rows, scores = [], {}
        for k, (w, h, px) in sorted(frames.items()):
            base_k = 1 if k <= half else half + 1  # the "off" phase of the same lighting
            _bw, _bh, base = frames.get(base_k, frames[min(frames)])
            diff = bytearray(len(px))
            score = 0
            for i in range(0, len(px), 3):
                d = max(0, sum(px[i : i + 3]) - sum(base[i : i + 3])) / 3
                v = min(255, int(d * args.gain))
                diff[i : i + 3] = bytes((v, v, int(v * 0.6)))
                if i // 3 >= w * h // 3:
                    score += d
            scores[k] = round(score / max(1, w * h * 2 // 3), 2)
            rows.append((px, diff))
            print(f"id {car} phase {k:2} {names.get((car, k), '?'):24} brightening {scores[k]}")
        w, h = frames[min(frames)][:2]
        sheet = bytearray()
        for px, diff in rows:
            for y in range(h):
                sheet += px[y * w * 3 : (y + 1) * w * 3] + diff[y * w * 3 : (y + 1) * w * 3]
        out = args.run / f"lights-sheet-{car}.png"
        vm.write_png(out, w * 2, h * len(rows), sheet)
        report[car] = {
            "phases": {str(k): {"name": names.get((car, k)), "brightening": s} for k, s in scores.items()},
            "sheet": out.name,
        }
        print(f"wrote {out}")
    (args.run / "lights-report.json").write_text(json.dumps(report, indent=1))


if __name__ == "__main__":
    sys.exit(main())
