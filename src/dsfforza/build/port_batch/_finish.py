"""Merge, lint, publish and verify a completed batch."""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import time
from pathlib import Path

from dsfforza.build import _fs, builder_version
from dsfforza.build.pack_reuse import MERGE_PLAN
from dsfforza.build.port_batch._merge import merge
from dsfforza.build.port_batch.ids import root_limit_of
from dsfforza.build.port_batch.lint import lint_all
from dsfforza.build.port_batch.outputs import (
    _abort_staged_packages,
    _commit_staged_packages,
    _stage_packages,
    build_gui,
    pack_outputs,
    write_manifest,
    write_packages,
    write_report,
)
from dsfforza.build.port_batch.plan import write_plan
from dsfforza.build.port_batch.runtime import emit, lint_jobs


def _finish_staged_packages(
    out_dir: Path,
    pkg_fut,
    pkg_pool,
    timings: dict,
    progress,
    *,
    abort: bool,
    drop_existing: bool,
    stage_result: dict | None = None,
) -> bool:
    """Join any pending async package stage and commit or abort it; returns True if committed."""
    committed = False
    try:
        if abort:
            if pkg_fut is not None:
                with contextlib.suppress(BaseException):
                    pkg_fut.result()
            _abort_staged_packages(out_dir, drop_existing=drop_existing)
        elif stage_result is not None or pkg_fut is not None:
            result = stage_result if stage_result is not None else pkg_fut.result()
            _commit_staged_packages(out_dir, result, timings, progress)
            committed = True
    finally:
        if pkg_pool is not None:
            pkg_pool.shutdown(wait=True)
    return committed


def _run_lint_gui_packages(
    args,
    dsf: Path,
    out_dir: Path,
    archive: Path,
    cars_out: list[dict],
    failed: list[dict],
    merged: dict,
    port_args,
    port_options: list[str],
    pack,
    timings: dict,
    progress,
) -> bool:
    """Run lint, GUI assets, and optional pipelined `.dsfcar` packaging; returns True if packages committed."""
    overlap_lint_gui = (
        args.gui
        and (getattr(args, "no_archive", False) or getattr(args, "packages", False))
        and getattr(args, "jobs", 1) >= 2
    )
    pipeline_packages = args.gui and getattr(args, "packages", False) and getattr(args, "jobs", 1) >= 2
    pkg_builder = pack.version if pack is not None else builder_version.current()
    pkg_pool = None
    pkg_fut = None
    stage_result: dict | None = None

    def _start_packages_async(images_snapshot: dict[str, object] | None = None) -> None:
        nonlocal pkg_pool, pkg_fut
        if not pipeline_packages or pkg_fut is not None:
            return
        from concurrent.futures import ThreadPoolExecutor

        pkg_pool = ThreadPoolExecutor(max_workers=1)
        # build_gui is still writing gui/gui.sp after on_pictures_ready; read pictures only
        # from pack/pictures/ so dsfcar.pack never races with add_pictures (#1073).
        pkg_fut = pkg_pool.submit(
            _stage_packages,
            args,
            out_dir,
            cars_out,
            progress,
            builder=pkg_builder,
            pack=pack,
            image_cache=images_snapshot,
            allow_gui_sp=False,
        )

    on_pics = _start_packages_async if pipeline_packages else None
    committed = False
    primary_failed = False
    try:
        if overlap_lint_gui:
            from concurrent.futures import ThreadPoolExecutor

            manifest_path = write_manifest(args, dsf, out_dir, archive, cars_out, failed, port_args, port_options)
            with ThreadPoolExecutor(max_workers=1) as pool:
                lint_fut = pool.submit(lint_merged, args, dsf, out_dir, archive, cars_out, merged, pack, timings)
                build_gui(
                    args,
                    dsf,
                    out_dir,
                    archive,
                    manifest_path,
                    cars_out,
                    merged,
                    pack,
                    timings,
                    on_pictures_ready=on_pics,
                )
                lint_fut.result()
            report_lint(cars_out, progress)
            # Wait for async dsfcar.pack to finish reading dngvehicles.json before atomically
            # replacing it on Windows (#1073).
            if pkg_fut is not None:
                if timings.get("gui_error"):
                    with contextlib.suppress(BaseException):
                        pkg_fut.result()
                else:
                    stage_result = pkg_fut.result()
                pkg_fut = None
            write_manifest(args, dsf, out_dir, archive, cars_out, failed, port_args, port_options)
        else:
            lint_merged(args, dsf, out_dir, archive, cars_out, merged, pack, timings)
            report_lint(cars_out, progress)
            manifest_path = write_manifest(args, dsf, out_dir, archive, cars_out, failed, port_args, port_options)
            if args.gui:
                build_gui(
                    args,
                    dsf,
                    out_dir,
                    archive,
                    manifest_path,
                    cars_out,
                    merged,
                    pack,
                    timings,
                    on_pictures_ready=on_pics,
                )
    except BaseException:
        primary_failed = True
        raise
    finally:
        gui_failed = bool(timings.get("gui_error"))
        if pkg_fut is not None or stage_result is not None or pkg_pool is not None:
            committed = _finish_staged_packages(
                out_dir,
                pkg_fut,
                pkg_pool,
                timings,
                progress,
                abort=primary_failed or gui_failed,
                drop_existing=not primary_failed and gui_failed,
                stage_result=stage_result,
            )
        elif not primary_failed and gui_failed and getattr(args, "packages", False):
            _abort_staged_packages(out_dir, drop_existing=True)
    return committed


def finish(
    args,
    dsf: Path,
    out_dir: Path,
    work: Path,
    ok: list[dict],
    failed: list[dict],
    port_args,
    port_options: list[str],
    timings: dict,
    started: float,
    results: dict,
    pack=None,
) -> None:
    """Merge, lint, manifest, Lua, GUI assets and the report. `pack`: a
    pack_reuse.PackReuse, to take from earlier builds what didn't change (the whole
    pack, lint results, garage pictures) and record this pack for later ones."""
    archive = out_dir / "dngvehicles.sp"
    progress = getattr(args, "progress", None)
    if not ok:
        write_report(out_dir, archive, [], failed, timings, started, args)
        raise SystemExit("no car was built")
    verify = copy.deepcopy((ok, failed)) if pack is not None and getattr(args, "verify_pack", False) else None
    reused = take_whole_pack(pack, ok, work, timings, progress)
    merged: dict = {}
    packages_done = False
    if pack is None:
        from dsfforza.build import pack_reuse

        # --no-pack-reuse / pack=None: drop any older pack record BEFORE lint/gui/packages
        # so neither gui_assets nor dsfcar.pack reads stale cached images or package indices.
        (out_dir / pack_reuse.FOLDER / pack_reuse.RECORD).unlink(missing_ok=True)
        (out_dir / pack_reuse.FOLDER / "packages.index.json").unlink(missing_ok=True)
    if reused is not None:
        cars_out, merge_failed = reused
        failed += merge_failed
        emit_failures(progress, merge_failed)
        report_lint(cars_out, progress)
        write_manifest(args, dsf, out_dir, archive, cars_out, failed, port_args, port_options)
    else:
        cars_out, merge_failed = merge_built(args, dsf, archive, ok, work, merged, timings, progress)
        failed += merge_failed
        emit_failures(progress, merge_failed)
        if not cars_out:
            if pack is not None:
                pack.forget()
            write_report(out_dir, archive, [], failed, timings, started, args, results)
            raise SystemExit("no car could be merged")
        packages_done = _run_lint_gui_packages(
            args, dsf, out_dir, archive, cars_out, failed, merged, port_args, port_options, pack, timings, progress
        )
    if pack is not None:
        t = time.time()
        pack.save(
            merge_failed,
            pack_outputs(out_dir, cars_out, gui=args.gui) + pack.image_outputs(),
            timings.get("gui_error"),
        )
        timings["pack_record"] = round(time.time() - t, 1)
        timings["pack_reuse_stats"] = pack.stats
    if getattr(args, "packages", False) and not packages_done:
        if timings.get("gui_error"):
            _abort_staged_packages(out_dir, drop_existing=True)
        else:
            write_packages(
                args,
                out_dir,
                cars_out,
                timings,
                progress,
                builder=pack.version if pack is not None else builder_version.current(),
                pack=pack,
            )
    if verify is not None:
        t = time.time()
        verify_pack(args, dsf, out_dir, work, verify[0], verify[1], port_args, port_options, results)
        timings["verify_pack"] = round(time.time() - t, 1)
    write_report(out_dir, archive, cars_out, failed, timings, started, args, results)
    emit(progress, "done", report=str(out_dir / "batch-report.json"))
    if getattr(args, "clean_work", False):
        for c in cars_out:
            (work / f"{c['media']}.chnk").unlink(missing_ok=True)


def take_whole_pack(pack, ok: list[dict], work: Path, timings: dict, progress) -> tuple[list, list] | None:
    """(the manifest's cars, the merge's failures) of an earlier pack of the same cars,
    settings and builder version, taken whole (pack_reuse.PackReuse.take_whole); else None."""
    if pack is None:
        return None
    t = time.time()
    pack.prepare(ok, work)
    earlier = pack.whole()
    timings["pack_check"] = round(time.time() - t, 1)
    if earlier is None:
        return None
    print(f"pack: the same cars, settings and builder version as {earlier.folder}'s pack; reusing it")
    emit(progress, "pack_reused", source=str(earlier.folder), cars=len(ok))
    t = time.time()
    reused = pack.take_whole(earlier)
    timings["pack_reuse"] = round(time.time() - t, 1)
    return reused


def emit_failures(progress, failures: list[dict]) -> None:
    """A car_failed event for each car the merge left out."""
    for f in failures:
        emit(progress, "car_failed", media=f["media"], cause=f.get("cause"), error=f.get("error"))


def merge_built(
    args, dsf: Path, archive: Path, ok: list[dict], work: Path, merged: dict, timings: dict, progress
) -> tuple[list[dict], list[dict]]:
    """merge the built cars into `archive` (not written with --no-archive or past a CHNK's
    size; `merged` gets register_cars' info): (the manifest's cars, the cars left out)."""
    t = time.time()
    print(f"merging {len(ok)} cars into {archive}")
    emit(progress, "merge", cars=len(ok))
    cars_out, merge_failed = merge(
        dsf,
        archive,
        ok,
        work,
        root_limit=root_limit_of(args),
        write=not getattr(args, "no_archive", False),
        info=merged,
    )
    timings["merge"] = round(time.time() - t, 1)
    return cars_out, merge_failed


def lint_merged(
    args, dsf: Path, out_dir: Path, archive: Path, cars: list[dict], merged: dict, pack, timings: dict
) -> None:
    """upvh lint for the merged cars (lint_all sets each car's "lint"): from the archive, or
    from its merge plan (MERGE_PLAN) when it wasn't written; with `pack` only the cars
    whose lint can't be taken from an earlier pack (pack_reuse.PackReuse.lint)."""
    progress = getattr(args, "progress", None)
    plan = out_dir / MERGE_PLAN
    if merged.get("written", True):
        plan.unlink(missing_ok=True)  # an earlier build's
        lint_source = archive
    else:  # too large for one CHNK (or --no-archive): lint merges the cars in memory
        lint_source = write_plan(plan, dsf, merged["plan"])
    t = time.time()
    parallel = lint_jobs(args.jobs)
    if pack is None:
        emit(progress, "lint", cars=len(cars), total=len(cars))
        lint_all(lint_source, dsf, cars, parallel)
    else:

        def run(some: list[dict], defined: set[int]) -> dict:
            print(f"lint: {len(some)} of {len(cars)} cars")
            emit(progress, "lint", cars=len(some), total=len(cars))
            return lint_all(lint_source, dsf, some, parallel, facts=True, defined=defined)

        pack.lint(cars, run)
    timings["lint"] = round(time.time() - t, 1)


def report_lint(cars: list[dict], progress) -> None:
    """Name the cars that failed lint (they stay in the archive, listed as failed)."""
    lint_failed = [c for c in cars if c.get("lint") != "ok"]
    if lint_failed:
        print(f"{len(lint_failed)} car(s) failed lint; they stay in the archive but are listed as failed")
    for c in lint_failed:
        emit(progress, "lint_failed", media=c["media"], text=c.get("lint"))


VERIFY_FOLDER = "pack-verify"


def verify_pack(args, dsf, out_dir, work, ok, failed, port_args, port_options, results) -> None:
    """--verify-pack: a full pack of the same cars into out_dir/pack-verify (nothing
    reused) must give the same files as this one; raise SystemExit when any differs."""
    import shutil

    folder = out_dir / VERIFY_FOLDER
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    print(f"--verify-pack: a full pack into {folder} to compare")
    check = argparse.Namespace(**{**vars(args), "progress": None, "clean_work": False, "reuse_record": None})
    from dsfforza.game import gui_assets

    gui_assets._TEXT_PLATES.clear()  # drawn again, not taken from the pack being checked
    finish(check, dsf, folder, work, ok, failed, port_args, port_options, {}, time.time(), results, pack=None)
    diffs = compare_packs(out_dir, folder, gui=args.gui)
    if diffs:
        raise SystemExit(
            f"--verify-pack: the pack differs from a full pack of the same cars in {len(diffs)} file(s): "
            f"{'; '.join(diffs[:8])}. The full pack is in {folder}; build with --no-pack-reuse, and see "
            "research/batch.md, 'Pack reuse'."
        )
    print("--verify-pack: identical to a full pack")
    shutil.rmtree(folder, ignore_errors=True)


def compare_packs(mine: Path, full: Path, *, gui: bool) -> list[str]:
    """What differs between two packs of the same cars: the archive, the Lua, the manifest
    (but its time and archive path) and every file of the full pack's gui/."""
    diffs = []

    def same(a: Path, b: Path) -> bool:
        if not a.exists() and not b.exists():  # neither wrote it (dngvehicles.sp past 4 GiB)
            return True
        if not a.is_file() or not b.is_file() or a.stat().st_size != b.stat().st_size:
            return False
        return _fs.sha256_file(a) == _fs.sha256_file(b)

    for rel in ("dngvehicles.sp", "dngvehicles.lua"):
        if not same(mine / rel, full / rel):
            diffs.append(rel)

    def manifest(folder: Path) -> dict:
        data = json.loads((folder / "dngvehicles.json").read_text(encoding="utf-8"))
        data.pop("created", None)
        data.pop("archive", None)
        return data

    if manifest(mine) != manifest(full):
        diffs.append("dngvehicles.json")
    if gui:
        for path in sorted((full / "gui").rglob("*")):
            if path.is_file():
                rel = path.relative_to(full).as_posix()
                if not same(mine / rel, path):
                    diffs.append(rel)
        expected = set(pack_outputs(full, json.loads((full / "dngvehicles.json").read_text())["cars"], gui=gui))
        extra = [
            rel
            for rel in pack_outputs(mine, json.loads((mine / "dngvehicles.json").read_text())["cars"], gui=gui)
            if rel.startswith("gui/") and rel not in expected
        ]
        diffs += [f"{rel} (not in the full pack)" for rel in extra]
    return diffs
