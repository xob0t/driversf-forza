"""Port many Forza cars into one dngvehicles.sp (batch mode for src/dsfforza/build/port_car.py).

    uv run dsff port_batch plan  [selection]            # what would be built, with hosts
    uv run dsff port_batch build --out out/batch/b1 [selection] [--jobs 6] [--gui] \\
        [--port "--vehicle-buffer --damage"]

Selection (combinable; a list keeps its order, filters keep roster order):

    --car NAME[@fh1|@fm4] ...   --list FILE (one car per line, # comments)
    --game fh1|fm4              only cars taken from that game (FH1 is preferred when on both)
    --make NIS,BMW,Ford         Forza make code or make name
    --body sedan,hatch,...      host_select body class: sedan coupe convertible hatch supercar
                                muscle suv pickup race (race cars are left out unless named)
    --year 1960-1979            --no-counterpart / --counterpart (a vanilla DSF car of the same model)
    --exclude NAME ...          --diverse N (round-robin over body classes, N cars)  --max N

Every car is built by port_car.build_car in its own worker process (Idle
priority, at most --jobs at a time, a new one only while the job pool's RAM
budget has its peak, WORKER_RAM; jobpool.py), which writes the car's three VEHC entries to work/<media>.chnk and
a report. The merge then registers them into one copy of the vanilla archive
(SSLP/VSCT records), checks the root entry limit (--root-limit, default 1100:
150 vanilla cars plus at most 215 new ones; dsfcars.asi's archive module lifts
it, research/spool-limits.md) and UID clashes (a car that clashes is left out
and the rest merged again), writes the archive, and lints every car.
A car that fails in src/dsfforza/convert/damage/ is retried once without --damage, one
that fails in the cockpit step once with --no-cockpit (the host's interior),
and a worker that times out or dies without a report is not retried; a car
that still fails is left out and listed with its cause (the innermost
tools module and exception), and the rest still ship. Extractions are cached
in out/cache/<game>/<media>/ (port_car), and --resume reuses every car an
earlier run in the same --out built with the same ID and options.
--reuse DIR copies each car an earlier build made under the same builder version, with
the same options and own source (its disc or DLC pack by identity;
src/dsfforza/build/builder_version.py, work/<media>.job.json) under any model ID and
converts only the rest (repeat it for several builds; the first match wins); --verify-reuse N
(default 2) converts N of the reused cars again and stops the build if any differs
(research/batch.md, "Reuse"). Every build also takes cars from the car store all worktrees
share and puts its own in, by the same rule (src/dsfforza/build/carstore.py; --no-store:
neither). --roster is dsff install's selection and IDs.

ID policy (research/batch.md): the garage lists model IDs 0..303 only
(research/gui-assets.md) and vanilla cars use 62..303, so the first cars of a
batch get IDs 1..61 (garage-visible), the rest 304 upwards (traffic, Shift and
scripts, but never the garage). --id-policy high puts every car at 304+
(the range confirmed in game); --first-id moves the high range.
--id-policy asi is for installs with dsfcars.asi (tools/asi, research/asi.md):
its garage module lists IDs up to 2200 in up to 256 maker groups and keeps the
save flags of IDs 304+ in a side file, so every car can be in the garage. Cars
get every free ID in order: 1..61, the 92 IDs in 62..303 the vanilla archive
leaves unused, then --first-id up; cars that won't fit a maker group get a note.

Outputs in --out DIR: dngvehicles.sp (only when it fits in one CHNK, below 4 GiB,
and without --no-archive; else dngvehicles.plan.json, the merge that lint reads in
memory: research/batch.md, "Builds past 4 GiB"), dngvehicles.json (port_car's manifest
format, plus "batch": failures and timings), dngvehicles.lua (the
dsfcars\\ported.lua for register.lua), batch-report.json (per car its
engine sound: Forza source banks, loops used, pitch ranges, SBAK size, or why
it kept the host's), sound/<media>/ (sweep_new.wav and sweep_template.wav
previews, wav/ loops, report.json; src/dsfforza/convert/engine_sound.py) and, with --gui,
gui/ (gui.sp, Fonts.fchunk, hud.lua from src/dsfforza/game/gui_assets.py; when that step
fails, a gui/ already there is moved to gui-stale-<time>/, since it doesn't
match the new archive and install.ps1 would install it). A car whose
sound step crashes is retried once with --no-forza-sound. Every
port_car option is accepted inside --port "..." (e.g. --damage, --host 266,
--mdxn-limit 0x2C0000).

The game folder is read from --dsf (DIR/Install/dngvehicles.sp) and passed to
the other tools as DSF_GAME_DIR; derived data the tools need (vehiclestats.lua,
gamedb.slt) is made by src/dsfforza/game/game_data.py prepare when missing.
"""

from __future__ import annotations

import argparse
import contextlib
import sys
from pathlib import Path

from dsfforza import REPO, safe_stdio
from dsfforza.build.port_batch._worker import worker, worker_loop
from dsfforza.build.port_batch.build import cmd_build
from dsfforza.build.port_batch.ids import HIGH_FIRST_ID
from dsfforza.build.port_batch.report import cmd_remerge
from dsfforza.build.port_batch.runtime import DEFAULT_PORT_OPTIONS, WORKER_RAM, default_jobs
from dsfforza.build.port_batch.selection import cmd_plan
from dsfforza.formats.chnk import ENTRY_LIMIT
from dsfforza.game import game_paths

ROSTER = REPO / "tools" / "batches" / "all.txt"
ROSTER_ROOT_LIMIT = 3003  # install.ASI_ROOT_LIMIT: every base ID below 1000 plus SSIC, DMWK, BINF


def roster_selection(args) -> None:
    """--roster: the cars and IDs of dsff install's build (tools/batches/all.txt, then the FM4
    DLC packs' cars; --id-policy asi, --root-limit 3003), so its cars get the IDs dsff
    install's build gives them, and the car store's full builds match it."""
    if getattr(args, "roster", False):
        args.list = [*(args.list or []), ROSTER]
        args.fm4_dlc_cars = True
        args.id_policy = "asi"
        args.root_limit = ROSTER_ROOT_LIMIT


def _roster_argument(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--roster",
        action="store_true",
        help="the cars and IDs of dsff install's build: --list tools/batches/all.txt --fm4-dlc-cars "
        "--id-policy asi --root-limit 3003",
    )


class _PortBatchParser(argparse.ArgumentParser):
    """ArgumentParser subclass that resolves `host_free` on `plan` and `build` subcommands."""

    def parse_known_args(self, args=None, namespace=None):
        ns, rest = super().parse_known_args(args, namespace)
        if getattr(ns, "cmd", None) in ("plan", "build"):
            ns.host_free = not getattr(ns, "legacy_host", False)
        return ns, rest


def build_parser() -> argparse.ArgumentParser:
    """The plan / build / remerge command line (src/dsfforza/build/install.py builds its
    port_batch arguments with it too)."""
    parser = _PortBatchParser(
        description=__doc__.splitlines()[0], formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "build"):
        p = sub.add_parser(name)
        p.add_argument(
            "--dsf",
            type=Path,
            default=None,
            help="vanilla Install/dngvehicles.sp (only read; default: from $DSF_GAME_DIR); "
            "its game folder is used for the rest",
        )
        p.add_argument(
            "--iso", type=Path, action="append", help="Forza disc images, any file names (default: assets/*.iso)"
        )
        p.add_argument(
            "--cache-only",
            action="store_true",
            help="build strictly from already-extracted out/cache and out/db without reading Forza disc images or DLC packs",
        )
        p.add_argument("--cache", type=Path, default=REPO / "out" / "cache", help="extraction cache")
        p.add_argument("--car", action="append", metavar="NAME[@fh1|@fm4]")
        p.add_argument("--list", type=Path, action="append", help="file with one car per line")
        p.add_argument(
            "--fm4-dlc-cars",
            action="store_true",
            help="also every car of tools/batches/fm4-dlc.txt that the FM4 DLC packs found have",
        )
        p.add_argument(
            "--no-fm4-dlc",
            action="store_true",
            help="leave the FM4 DLC packs under assets/ out (roster, gamedb; src/dsfforza/build/fm4_dlc.py)",
        )
        p.add_argument("--game", choices=("fh1", "fm4", "FH1", "FM4"))
        p.add_argument("--make", help="comma-separated make codes or names")
        p.add_argument("--body", help="comma-separated body classes")
        p.add_argument("--year", help="range, e.g. 1960-1979")
        p.add_argument("--no-counterpart", action="store_true", help="only cars DSF has no same-model car for")
        p.add_argument("--counterpart", action="store_true", help="only cars DSF has a same-model car for")
        p.add_argument("--exclude", action="append", metavar="NAME")
        p.add_argument("--diverse", type=int, metavar="N", help="N cars spread over body classes and makes")
        p.add_argument("--max", type=int)
        p.add_argument(
            "--id-policy",
            choices=("garage", "high", "asi"),
            default="garage",
            help="garage (default): IDs 1..61 first, then --first-id up; high: --first-id up only; "
            "asi: every free ID from 1 (vanilla gaps in 62..303 too), then --first-id up, garage-listed "
            "through dsfcars.asi (research/asi.md)",
        )
        p.add_argument("--first-id", type=int, default=HIGH_FIRST_ID)
        p.add_argument(
            "--root-limit",
            type=int,
            default=ENTRY_LIMIT,
            help=f"root entries allowed (default {ENTRY_LIMIT}, the vanilla reader); "
            "more needs dsfcars.asi [archive], e.g. 3003 for every base ID below 1000",
        )
        _roster_argument(p)
        hf_group = p.add_mutually_exclusive_group()
        hf_group.add_argument(
            "--host-free",
            dest="_host_free_explicit",
            action="store_true",
            default=None,
            help="single-template host-free build against 266 Desanne (default; #903)",
        )
        hf_group.add_argument(
            "--legacy-host",
            action="store_true",
            help="opt out of host-free mode and use per-car vanilla host selection (host_select.py)",
        )
        if name == "plan":
            p.add_argument("--tsv", type=Path)
        elif name == "build":
            p.add_argument("--out", type=Path, required=True, help="output folder")
            p.add_argument(
                "--jobs",
                type=int,
                default=default_jobs(),
                help="worker processes of this build at most (default: one per logical CPU, as many as "
                f"{WORKER_RAM / (1 << 30):.1f} GB each fits in the RAM: {default_jobs()} here; out/gentle caps it "
                "at 2). Every build and survey on the PC takes its slots from one job pool, as its RAM budget "
                "allows (jobpool.py)",
            )
            p.add_argument("--port", help=f"port_car options for every car (default: {DEFAULT_PORT_OPTIONS!r})")
            p.add_argument(
                "--host-free-hierarchy",
                action="store_true",
                help="pass --host-free-hierarchy to port_car (enabled automatically by default host-free "
                "mode, or opt-in on top of --legacy-host; isolated in carstore/reuse keys)",
            )
            p.add_argument("--gui", action="store_true", help="also build gui.sp, Fonts.fchunk and hud.lua")
            p.add_argument(
                "--packages",
                action="store_true",
                help="also write one car package per car to <out>/packages (<key>.dsfcar; with --gui for "
                "their garage pictures; what install.ps1 installs; research/car-packages.md)",
            )
            from dsfforza.build import car_compression

            car_compression.add_option(p)
            p.add_argument(
                "--no-archive",
                action="store_true",
                help="don't write the merged dngvehicles.sp (the car packages don't need it; it is never "
                "written past 4 GiB, a CHNK's limit): lint merges the cars in memory and the garage "
                "pictures render from smaller archives",
            )
            p.add_argument(
                "--wide-glyphs",
                action="store_true",
                help="with --gui: every car its own HUD badge/plate as 16-bit glyphs "
                "(needs dsfcars.asi [hud]; gui_assets.py --wide-glyphs)",
            )
            p.add_argument(
                "--resume",
                action="store_true",
                help="reuse cars an earlier run in --out built under the same version and options",
            )
            p.add_argument(
                "--reuse",
                type=Path,
                action="append",
                metavar="DIR",
                help="copy each car an earlier build in DIR made under the same builder version, with the "
                "same options and own source (work/<media>.job.json) under any model ID instead of "
                "converting it again (research/batch.md, 'Reuse'); repeat to reuse from several builds "
                "(the first with a match wins)",
            )
            p.add_argument(
                "--verify-reuse",
                type=int,
                default=None,
                metavar="N",
                help="build N random reused cars again and stop if any differs (default 2 with --reuse, "
                "0 for cars from the car store alone; 0: off)",
            )
            p.add_argument("--verify-seed", type=int, help="the random seed of --verify-reuse (default: random)")
            p.add_argument(
                "--verify-mismatch",
                choices=("stop", "rebuild"),
                default="stop",
                help="when --verify-reuse finds a car that differs: stop the build (default), or use the fresh "
                "copy and convert the other cars reused from the same build again (dsff install)",
            )
            p.add_argument(
                "--no-store",
                action="store_true",
                help="neither take cars from the car store all worktrees share nor put this build's in "
                "(src/dsfforza/build/carstore.py; DSFFORZA_STORE=off does the same)",
            )
            p.add_argument(
                "--no-pack-reuse",
                action="store_true",
                help="always merge, lint and draw every car (default: take what didn't change from this "
                "folder's and the --reuse builds' packs; src/dsfforza/build/pack_reuse.py)",
            )
            p.add_argument(
                "--verify-pack",
                action="store_true",
                help="after the pack, make a full pack into <out>/pack-verify and stop if any file differs",
            )
            p.add_argument(
                "--clean-work",
                action="store_true",
                help="delete the per-car chunk files afterwards (default: keep them for remerge)",
            )
    r = sub.add_parser("remerge", help="re-assemble an earlier build under another ID policy (no conversion)")
    r.add_argument("source", type=Path, help="an earlier build's --out folder (with work/)")
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--dsf", type=Path, default=None, help="default: from $DSF_GAME_DIR")
    r.add_argument("--id-policy", choices=("garage", "high", "asi"), default="high")
    r.add_argument("--first-id", type=int, default=HIGH_FIRST_ID)
    r.add_argument(
        "--root-limit",
        type=int,
        default=ENTRY_LIMIT,
        help=f"root entries allowed (default {ENTRY_LIMIT}; more needs dsfcars.asi [archive])",
    )
    r.add_argument("--jobs", type=int, default=4)
    r.add_argument("--gui", action="store_true")
    r.add_argument("--wide-glyphs", action="store_true", help="with --gui: 16-bit HUD glyphs (dsfcars.asi [hud])")
    return parser


def main(argv: list[str] | None = None) -> None:
    """port_batch's command line. `_worker JOB` runs one car's worker process (run_workers
    starts them)."""
    argv = sys.argv[1:] if argv is None else argv
    safe_stdio()  # python -m dsfforza.build.port_batch, and the _worker processes
    with contextlib.suppress(AttributeError, ValueError):
        sys.stdout.reconfigure(line_buffering=True)
    if argv[:1] == ["_worker"]:
        sys.exit(worker(Path(argv[1])))
    if argv[:1] == ["_worker_loop"]:
        sys.exit(worker_loop())
    args = build_parser().parse_args(argv)
    roster_selection(args)
    args.dsf = game_paths.vanilla(args.dsf)  # the original when a dsfforza install replaced it
    {"plan": cmd_plan, "build": cmd_build, "remerge": cmd_remerge}[args.cmd](args)
