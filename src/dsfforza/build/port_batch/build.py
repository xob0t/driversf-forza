"""Plan a batch, reuse matching cars and convert the rest."""

from __future__ import annotations

import shlex
import time
from pathlib import Path

from dsfforza.build import builder_version, gentle
from dsfforza.build.port_batch._finish import finish
from dsfforza.build.port_batch.ids import assign_ids, root_limit_of, vanilla_ids
from dsfforza.build.port_batch.pool import run_workers
from dsfforza.build.port_batch.report import print_version, report_accel_status, verify_reused
from dsfforza.build.port_batch.reuse import STORE, Reuse, open_pack_reuse, open_reuse, store_cars, take_earlier
from dsfforza.build.port_batch.roster import Pick, select
from dsfforza.build.port_batch.runtime import DEFAULT_PORT_OPTIONS, emit, game_from_dsf, port_car_args
from dsfforza.build.port_batch.selection import common, print_plan
from dsfforza.build.port_batch.timings import longest_first, remember_attempts, remember_seconds, remembered_attempts


def _resolve_batch_port_options(args, port_options: list[str]) -> list[str]:
    """Normalize `port_options` for host-free / `--legacy-host` / `--cache-only` so default
    and explicit `--host-free` share carstore keys while `--legacy-host` and explicit
    `--host <id>` never collide with host-free builds."""
    opts = list(port_options)
    if getattr(args, "host_free_hierarchy", False) and "--host-free-hierarchy" not in opts:
        opts.append("--host-free-hierarchy")
    legacy_flag = bool(getattr(args, "legacy_host", False))
    explicit_hf = getattr(args, "_host_free_explicit", None) is True
    if legacy_flag:
        if "--host-free" in opts:
            raise SystemExit("--legacy-host cannot be combined with --host-free in --port")
        if "--legacy-host" not in opts:
            opts.append("--legacy-host")
    elif explicit_hf:
        if "--legacy-host" in opts:
            raise SystemExit("--host-free cannot be combined with --legacy-host in --port")
        if "--host-free" not in opts:
            opts.append("--host-free")
    elif getattr(args, "host_free", False):
        probe = port_car_args(["--dsf", "x.sp", "--out", "y.sp", "--car", "X"] + opts)
        if getattr(probe, "host_free", True) and "--host-free" not in opts:
            opts.append("--host-free")
    if getattr(args, "cache_only", False) and "--cache-only" not in opts:
        opts.append("--cache-only")
    return opts


def cmd_build(args) -> None:
    """port_batch build: plan the selection, take what earlier builds and the car store
    have, convert the rest, then merge, lint and pack every car (finish)."""
    started = time.time()
    timings = {}
    dsf, isos, cars, dbs = common(args)
    out_dir = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    archive = out_dir / "dngvehicles.sp"
    if archive.resolve() == dsf.resolve():
        raise SystemExit("refusing to overwrite the vanilla archive")
    work = out_dir / "work"
    work.mkdir(exist_ok=True)
    port_options = _resolve_batch_port_options(
        args, shlex.split(args.port if args.port is not None else DEFAULT_PORT_OPTIONS, posix=True)
    )
    port_args = port_car_args(["--dsf", str(dsf), "--out", str(archive), "--car", "X"] + port_options)
    if hasattr(port_args, "host_free"):
        args.host_free = port_args.host_free
    if hasattr(port_args, "host") and port_args.host != "auto":
        args._plan_host = port_args.host
    progress = getattr(args, "progress", None)

    picks, skipped, root_limit = plan_build(args, dsf, isos, cars, dbs)
    warm_caches(dsf, port_args)
    timings["plan"] = round(time.time() - started, 1)

    jobs = build_jobs(picks, dsf, isos, args.cache, port_options, out_dir)
    print_version()
    store, reuse = open_reuse(args, work)
    t = time.time()
    reused = take_earlier(jobs, work, resume=args.resume, reuse=reuse)
    if reuse is not None:
        timings["reuse_check"] = round(time.time() - t, 1)
    for job in jobs:
        job["requested_options"] = list(job["port_options"])
    t = time.time()
    args.jobs = gentle.jobs(args.jobs)
    converted = convert_cars(jobs, reused, work, args.jobs, reuse, progress=progress)
    results = {**reused, **converted}
    timings["convert"] = round(time.time() - t, 1)
    if reuse is not None:
        verify_reused(args, reuse, jobs, work, results, timings)
    if store is not None:
        t = time.time()
        store_cars(store, reuse, jobs, work, results)
        timings["store"] = round(time.time() - t, 1)
    ok, failed = split_results(picks, skipped, results)
    pack = open_pack_reuse(args, dsf, out_dir, root_limit, reuse, store)
    finish(args, dsf, out_dir, work, ok, failed, port_args, port_options, timings, started, results, pack)


def plan_build(args, dsf: Path, isos: list[Path], cars: dict, dbs: dict[str, Path]) -> tuple[list, list, int]:
    """build's plan: (the selected cars with their IDs, the ones left out with their notes,
    the root limit). The plan is printed and sent as the plan event."""
    picks = select(args, cars, dsf, dbs)
    vanilla_entries, taken = vanilla_ids(dsf)
    assign_ids(picks, taken, args.id_policy, args.first_id, isos)
    skipped = [p for p in picks if p.notes and not p.placeholder]
    picks = [p for p in picks if not p.notes]
    root_limit = root_limit_of(args)
    room = (root_limit - vanilla_entries) // 3  # 453 root entries in the vanilla archive
    if len(picks) > room:
        raise SystemExit(
            f"{len(picks)} cars: the archive root holds at most {room} new ones (--root-limit {root_limit})"
        )
    print_plan(picks + skipped)
    emit(
        getattr(args, "progress", None),
        "plan",
        cars=[p.media for p in picks],
        skipped=[{"media": p.media, "error": "; ".join(p.notes)} for p in skipped],
    )
    return picks, skipped, root_limit


def warm_caches(dsf: Path, port_args) -> None:
    """Fill the caches every worker reads once, so the workers only read them: the host
    survey, the handling fleet (--handling dsf), the vanilla sound banks' index, and the
    interior glass donor library (preventing an N-worker rebuild race on a fresh commit)."""
    from dsfforza.build import host_select

    host_select.survey(dsf)
    if port_args.handling == "dsf" and not port_args.no_handling:
        from dsfforza.build import handling_dsf

        handling_dsf.load_fleet(dsf)
    if not port_args.no_forza_sound:
        from dsfforza.convert import engine_sound

        engine_sound.vanilla_index(dsf)  # templates and reserved Wwise IDs (out/cache/sound/vanilla-banks.json)
    if not getattr(port_args, "no_cockpit", False):
        from dsfforza.convert import glass

        with dsf.open("rb") as stream:
            glass.donor_library(stream)


def build_jobs(
    picks: list[Pick], dsf: Path, isos: list[Path], cache: Path, port_options: list[str], out_dir: Path
) -> list[dict]:
    """A worker job per car: the car and its ID, the inputs and port_car options, the
    builder version (builder_version.car_key reads them: the reuse rule), and where its
    outputs go (out_dir/work, out_dir/sound)."""
    work = out_dir / "work"
    version = builder_version.current()
    return [
        {
            "builder": version,
            "media": p.media,
            "game": p.game,
            "year": p.year,
            "games": p.games,
            "source": p.source,
            "spool_id": p.spool_id,
            "dsf": str(dsf),
            "game_dir": str(game_from_dsf(dsf)),
            "cache": str(cache),
            "isos": [str(i) for i in isos],
            "port_options": port_options,
            "sound_dir": str(out_dir / "sound"),
            "chunk": str(work / f"{p.media}.chnk"),
            "report": str(work / f"{p.media}.json"),
        }
        for p in picks
    ]


def convert_message(todo: int, jobs: int, reused: dict, reuse: Reuse | None) -> str:
    """The line build prints before converting: how many cars, how many at a time and at
    which priority, and where the reused ones came from."""
    priority = "Idle priority: out/gentle" if gentle.enabled() else "Idle priority"
    text = f"building {todo} cars, {jobs} at a time ({priority})"
    if not reused:
        return text
    if reuse is not None and reuse.taken:
        sources = [*map(str, reuse.sources), *([STORE] if reuse.store else [])]
        return text + f"; {len(reused)} reused from {', '.join(sources)}"
    return text + f"; {len(reused)} reused from the last run"


def convert_cars(
    jobs: list[dict], reused: dict, work: Path, parallel: int, reuse: Reuse | None, *, progress
) -> dict[str, dict]:
    """Convert every car not taken from an earlier build (run_workers, the longest first),
    and remember their times and attempts for later builds. Returns {media: report}."""
    todo = [j for j in jobs if j["media"] not in reused]
    print(convert_message(len(todo), parallel, reused, reuse))
    if reuse is not None:
        reuse.summary()
    if todo:
        report_accel_status()
    emit(
        progress,
        "convert",
        todo=[j["media"] for j in todo],
        reused=sorted(reused),
        rebuilt=dict(reuse.rebuilt) if reuse is not None else {},
        jobs=parallel,
        gentle=gentle.enabled(),
    )
    for job in todo:
        job["probe_attempts"] = remembered_attempts(job)
    converted = run_workers(longest_first(todo), work, parallel, progress=progress)
    remember_seconds(converted.values())
    remember_attempts(converted.values())
    return converted


def split_results(picks: list[Pick], skipped: list[Pick], results: dict) -> tuple[list[dict], list[dict]]:
    """(the built cars' reports in plan order, the failures: the cars that failed, then the
    ones the plan left out, cause "not selected")."""
    ok = [results[p.media] for p in picks if results.get(p.media, {}).get("ok")]
    failed = [results[p.media] for p in picks if not results.get(p.media, {}).get("ok")]
    failed += [{"media": p.media, "ok": False, "cause": "not selected", "error": "; ".join(p.notes)} for p in skipped]
    return ok, failed
