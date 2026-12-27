"""Garage pictures for ported cars: Install/gui.sp images and their names."""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np

from dsfforza import REPO
from dsfforza.formats import chnk, xds
from dsfforza.formats import dds as dds_fmt

from .analysis import TONE_KEYS, fit_cameras, measure_layout, picture_tone, read_picture
from .backdrop import vanilla_backdrop, vanilla_backdrop_with_coverage
from .backdrop_masks import BACKDROP_MIN_OBS
from .layout import PANEL
from .pipeline import build, glyph_test
from .strings import read_strings
from .tables import find_picture, vanilla_file


def _coverage_heatmap(coverage: np.ndarray, panel: tuple[int, int, int, int] = PANEL) -> bytes:
    """RGBA heatmap of per-pixel unmasked observation counts inside `panel`:
    black=0 (unseen), red=1, orange=2, yellow=3..4, green=5..9, cyan=10..49, blue=50+."""
    h, w = coverage.shape
    x0, y0, x1, y1 = panel
    out = np.zeros((h, w, 4), np.uint8)
    sub = coverage[y0:y1, x0:x1]
    rgb = np.full((*sub.shape, 3), (40, 80, 220), np.uint8)
    for limit, colour in (
        (50, (40, 180, 220)),
        (10, (60, 200, 60)),
        (5, (240, 220, 40)),
        (3, (255, 140, 0)),
        (2, (220, 30, 30)),
        (1, (20, 20, 20)),
    ):
        rgb[sub < limit] = colour
    out[y0:y1, x0:x1, :3] = rgb
    out[y0:y1, x0:x1, 3] = 255
    return out.tobytes()


def _cmd_backdrop(args) -> None:
    import json

    from dsfforza.build import gentle

    gentle.set_idle()
    gentle.apply()
    img, cov = vanilla_backdrop_with_coverage(args.gui, rebuild=args.rebuild, jobs=args.jobs, cache_dir=args.cache_dir)
    x0, y0, x1, y1 = PANEL
    regions = {
        "panel": (x0, y0, x1, y1),
        "left_x_lt_140": (x0, y0, 140, y1),
        "text_area_0_68_138_190": (max(x0, 0), 68, 138, 190),
        "right_x_ge_140": (140, y0, x1, y1),
    }
    report: dict = {}
    for label, (rx0, ry0, rx1, ry1) in regions.items():
        sub = cov[ry0:ry1, rx0:rx1]
        tot = int(sub.size)
        report[label] = {
            "pixels": tot,
            "zero": int((sub == 0).sum()),
            "ge_1": int((sub >= 1).sum()),
            "ge_1_pct": round(100.0 * float((sub >= 1).mean()), 2),
            "ge_3": int((sub >= 3).sum()),
            "ge_3_pct": round(100.0 * float((sub >= 3).mean()), 2),
            "median_obs": float(np.median(sub)),
        }
    print(json.dumps(report, indent=1))
    if args.out is not None:
        args.out.mkdir(parents=True, exist_ok=True)
        xds.write_png(args.out / "backdrop.png", img.w, img.h, img.px)
        unseen = img.array().copy()
        known = cov[y0:y1, x0:x1] >= BACKDROP_MIN_OBS
        unseen[y0:y1, x0:x1, :3] = np.where(known[..., None], unseen[y0:y1, x0:x1, :3], (255, 0, 255))
        unseen[y0:y1, x0:x1, 3] = 255
        xds.write_png(args.out / "backdrop-unseen.png", img.w, img.h, unseen.tobytes())
        xds.write_png(args.out / "coverage-heatmap.png", img.w, img.h, _coverage_heatmap(cov))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="pictures, HUD glyphs and hud.lua for a port_car manifest")
    b.add_argument("manifest", type=Path, help="<out>.json from src/dsfforza/build/port_car.py")
    b.add_argument("--out", type=Path, default=Path("out/gui"))
    b.add_argument("--archive", type=Path, help="the ported archive (default: manifest with .sp)")
    b.add_argument(
        "--install-lua",
        action="store_true",
        help="also write hud.lua to tools/game/lua/dsfcars/hud.lua (register.lua applies it; "
        "only with the matching gui.sp and Fonts.fchunk copies installed)",
    )
    b.add_argument(
        "--control-codes",
        action="store_true",
        help="also use glyph codes 1..31 (except tab/newline/return; untested in game)",
    )
    b.add_argument(
        "--name",
        action="append",
        default=[],
        metavar="MEDIA=TEXT",
        help='model name for the nameplate, e.g. NIS_SkylineGTR_93="SKYLINE GT-R"',
    )
    b.add_argument(
        "--wide-glyphs",
        action="store_true",
        help="every car its own badge/plate as 16-bit glyphs on extra font pages "
        "(ManufacturerGlyph/ModelGlyph; needs dsfcars.asi [hud], else the one-byte codes show)",
    )
    b.add_argument(
        "--root-limit",
        type=int,
        default=chnk.ENTRY_LIMIT,
        help=f"gui.sp root entries before pictures share a SPOI (default {chnk.ENTRY_LIMIT}, the vanilla "
        "CHNK reader; dsfcars.asi [archive] lifts it, e.g. 16384: one SPOI per picture)",
    )
    b.add_argument("--jobs", type=int, default=1, help="processes for the car renders (default 1)")
    b.add_argument(
        "--iso", type=Path, action="append", help="Forza disc images, any file names (default: assets/*.iso)"
    )
    b.add_argument(
        "--fh1-thumbnails",
        action="store_true",
        help="FH1's own thumbnail where there is one instead of the render (eye level, mirrored)",
    )
    c = sub.add_parser("camera", help="measure the vanilla pictures' camera (or FH1 thumbnails') against renders")
    c.add_argument("--cars", default="", help="comma-separated vanilla picture names / media names (default: all)")
    c.add_argument("--thumbnails", type=Path, metavar="MANIFEST", help="fit the FH1 thumbnails of these ported cars")
    t = sub.add_parser("glyphtest", help="16-bit glyph stress test: numbered badges and plates, hud.lua for IDs")
    t.add_argument("--out", type=Path, default=Path("out/hud/glyphtest"))
    t.add_argument("--ids", required=True, help="comma-separated vehicle IDs (registered ports)")
    t.add_argument("--plates", type=int, default=400)
    t.add_argument("--badges", type=int, default=40)
    e = sub.add_parser("extract", help="a gui.sp picture as PNG")
    e.add_argument("name")
    e.add_argument("png", type=Path)
    e.add_argument("--gui", type=Path, default=None)
    tn = sub.add_parser("tone", help="tone of garage pictures' cars: vanilla picture next to a built one")
    tn.add_argument(
        "pairs",
        nargs="+",
        metavar="VANILLA=PORTED",
        help="vanilla picture name = picture name in --gui, e.g. chevrolet_volt=dsfforza_che_volt_11",
    )
    tn.add_argument("--gui", type=Path, required=True, help="a built gui.sp")
    ly = sub.add_parser("layout", help="measure the vanilla pictures' badge and plate cells and the badge box")
    ly.add_argument("--cars", default="", help="comma-separated vanilla picture names (default: all, about 10 min)")
    bd = sub.add_parser("backdrop", help="recover the vanilla garage backdrop and print per-region coverage")
    bd.add_argument("--out", type=Path, default=None, help="write backdrop, unseen-mask and heatmap PNGs here")
    bd.add_argument("--gui", type=Path, default=None)
    bd.add_argument("--rebuild", action="store_true", help="ignore cache and recompute from the 142 vanilla pictures")
    bd.add_argument("--jobs", type=int, default=None, help="worker processes for silhouette fitting")
    bd.add_argument("--cache-dir", type=Path, default=None, help="override cache directory")
    s = sub.add_parser("strings", help="search Locale global.fchunk strings")
    s.add_argument("pattern")
    args = parser.parse_args(argv)
    if args.cmd == "build":
        names = dict(n.split("=", 1) for n in args.name)
        build(
            args.manifest,
            args.out,
            names,
            args.archive,
            control_codes=args.control_codes,
            wide_glyphs=args.wide_glyphs,
            root_limit=args.root_limit,
            jobs=args.jobs,
            thumbnails=args.fh1_thumbnails,
            isos=args.iso,
        )
        if args.install_lua:
            target = REPO / "tools" / "game" / "lua" / "dsfcars" / "hud.lua"
            target.write_text((args.out / "hud.lua").read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
            print(f"installed {target}")
    elif args.cmd == "camera":
        fit_cameras(args.thumbnails, [c for c in args.cars.split(",") if c])
    elif args.cmd == "glyphtest":
        report = glyph_test(args.out, [int(i) for i in args.ids.split(",") if i], args.plates, args.badges)
        print(__import__("json").dumps(report, indent=1))
    elif args.cmd == "extract":
        args.gui = args.gui or vanilla_file("Install/gui.sp")
        with args.gui.open("rb") as stream:
            dds = find_picture(stream, chnk.read_chunk(stream, 0), args.name)
        if dds is None:
            raise SystemExit(f"{args.name}: not in {args.gui}")
        w, h, px = dds_fmt.decode_dds(dds)
        xds.write_png(args.png, w, h, px)
    elif args.cmd == "layout":
        import json

        from dsfforza.build import gentle, jobpool

        gentle.set_idle()
        gentle.apply()
        with jobpool.acquire("gui_assets layout"):
            result = measure_layout([n for n in args.cars.split(",") if n] or None)
        print(json.dumps(result, indent=1))
    elif args.cmd == "backdrop":
        _cmd_backdrop(args)
    elif args.cmd == "tone":
        vanilla_gui = vanilla_file("Install/gui.sp")
        backdrop = vanilla_backdrop(vanilla_gui)
        print(f"{'':40s} " + " ".join(f"{k:>6s}" for k in TONE_KEYS))
        for pair in args.pairs:
            vanilla_name, ported_name = pair.split("=", 1)
            for gui, name in ((vanilla_gui, vanilla_name), (args.gui, ported_name)):
                img = read_picture(gui, name)
                if img is None:
                    print(f"{name:40s} not in {gui}")
                    continue
                t = picture_tone(img, backdrop)
                print(f"{name:40s} " + " ".join(f"{t[k]:6.3f}" for k in TONE_KEYS))
    else:
        import re

        for sid, text in read_strings().items():
            if re.search(args.pattern, text, re.I):
                print(sid, text)
