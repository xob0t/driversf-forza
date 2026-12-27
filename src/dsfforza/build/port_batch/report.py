"""Report build status, verify reuse and remerge an earlier batch."""

from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path

from dsfforza import _accel
from dsfforza.build import builder_version, gentle
from dsfforza.build.port_batch._finish import finish
from dsfforza.build.port_batch.ids import assign_ids, vanilla_ids
from dsfforza.build.port_batch.pool import run_workers
from dsfforza.build.port_batch.reuse import Reuse, clear_work
from dsfforza.build.port_batch.roster import Pick
from dsfforza.build.port_batch.runtime import lower_priority, port_car_args, set_game_env


def print_version() -> None:
    """The builder version cars are reused by (builder_version), and when there is no reuse."""
    version = builder_version.current()
    if builder_version.reusable(version):
        print(f"builder version: {version}")
    else:
        print(
            f"builder version: {version or 'unknown'}: no car is reused or kept "
            "(uncommitted changes to the converter, or neither a release nor a git checkout)"
        )


def report_accel_status() -> None:
    """Warn on stderr when the native accelerator is missing, stale, or unloadable."""
    _accel.warn_if_unavailable()


def verify_reused(args, reuse: Reuse, jobs: list[dict], work: Path, results: dict, timings: dict) -> None:
    """--verify-reuse: a few reused cars converted again (Reuse.verify). One that differs
    stops the build (--verify-mismatch stop), or (rebuild, dsff install) its fresh copy is
    kept and its build's other cars are converted again; `results` gets their reports.
    The reuse record goes to args.reuse_record for the report."""
    progress = getattr(args, "progress", None)
    t = time.time()
    redo = reuse.verify(jobs, args.jobs, progress=progress, on_mismatch=getattr(args, "verify_mismatch", "stop"))
    timings["verify_reuse"] = round(time.time() - t, 1)
    if redo:
        import shutil

        t = time.time()
        by_media = {j["media"]: j for j in jobs}
        for media in redo:
            clear_work(work, media)
            shutil.rmtree(Path(by_media[media]["sound_dir"]) / media, ignore_errors=True)
        results.update(run_workers([by_media[m] for m in redo], work, args.jobs, progress=progress))
        timings["convert_again"] = round(time.time() - t, 1)
    for media in reuse.mismatch.get("fresh_copies", []):
        fresh = Path(work / f"{media}.json")
        with contextlib.suppress(OSError, ValueError):
            results[media] = json.loads(fresh.read_text(encoding="utf-8"))
    args.reuse_record = reuse.record()


def cmd_remerge(args) -> None:
    """A new archive from an earlier build's work/ folder under another ID policy:
    nothing is converted again, only the vehicle ID fields are rewritten."""
    started = time.time()
    set_game_env(args.dsf)
    lower_priority()
    source = args.source
    work = source / "work"
    old = json.loads((source / "dngvehicles.json").read_text(encoding="utf-8"))
    ok = []
    for c in sorted(old["cars"], key=lambda c: c["spool_id"]):
        report = json.loads((work / f"{c['media']}.json").read_text(encoding="utf-8"))
        if report.get("ok"):
            ok.append(report)
    _, taken = vanilla_ids(args.dsf)
    picks = [Pick(r["media"], r["game"], None, "", {}) for r in ok]
    assign_ids(picks, taken, args.id_policy, args.first_id)
    for r, p in zip(ok, picks):
        r["new_id"] = p.spool_id
    port_options = old.get("batch", {}).get("port_options", [])
    port_args = port_car_args(["--dsf", str(args.dsf), "--out", "x.sp", "--car", "X"] + port_options)
    args.jobs = gentle.jobs(args.jobs or 4)
    args.out.mkdir(parents=True, exist_ok=True)
    failed = list(old.get("batch", {}).get("failed", []))
    finish(
        args, args.dsf, args.out, work, ok, failed, port_args, port_options, {}, started, {r["media"]: r for r in ok}
    )
