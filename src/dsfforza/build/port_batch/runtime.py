"""Process environment, job budgets and batch defaults."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from dsfforza.build import gentle
from dsfforza.game import game_paths

WORKER_TIMEOUT = 45 * 60
# Each job kind's RAM in the job pool (jobpool.py): what its slot reserves while held. The kind's
# highest measured peak private bytes (the kernel's PeakPagefileUsage over the job's process tree),
# rounded up to 100 MiB (research/batch.md, "Job pool", "RAM measured", 2026-11-14).
WORKER_RAM = 800 << 20  # a conversion worker: 726 MiB single-car max, 725 MiB persistent (8 heaviest cars)
RENDER_RAM = 400 << 20  # a garage-picture render process: 304 MiB peak over the 10 largest chunks
LINT_RAM = 400 << 20  # an upvh lint-many process: 216 MiB (64 cars) to 362 MiB (all 721) on shallow --plan
DIFF_RAM = 2900 << 20  # a render_compare diff process, one car each: 2805 MiB over 80 cars (one drawing 20: 3381)
COMPARE_RAM = 1200 << 20  # a render_compare run process: 1123 MiB on the roster build (4 large cars)
RESCORE_RAM = 800 << 20  # a render_compare rescore process: 736 MiB
MEMO_RAM = 1200 << 20  # a door-count memo process (builder_version.Memo.fill): 1153 MiB, the roster's 716 cars
COCKPIT_SURVEY_RAM = 800 << 20  # a cockpit_survey process: 711 MiB (the six largest cars and 8 others)
PLATES_SURVEY_RAM = 1200 << 20  # a plates_survey process: 1172 MiB (12 cars, the largest among them)
DEFAULT_PORT_OPTIONS = "--vehicle-buffer --damage"


def game_from_dsf(dsf: Path) -> Path:
    """The game folder of a vanilla archive path (<game>/Install/dngvehicles.sp): one up
    from a dsfcars backup's copy, and the real game (game_paths.game_dir) for the repo's
    vanilla copy."""
    game = dsf.resolve().parent.parent
    # <game>/dsfcars-backup/Install/dngvehicles.sp (src/dsfforza/game/game_paths.py): the game is one up.
    if game == game_paths.REPO_VANILLA.resolve():  # the repo's vanilla copy (a junction in a worktree): the real game
        return game_paths.game_dir()
    return game.parent if game.name in game_paths.BACKUPS else game


def set_game_env(dsf: Path) -> None:
    """Point every tool at this game folder (host_select, gui_assets read DSF_GAME_DIR
    when imported, so call this before importing them)."""
    os.environ["DSF_GAME_DIR"] = str(game_from_dsf(dsf))


def free_ram() -> int | None:
    """Bytes of RAM free now (None outside Windows)."""
    return _memory_status("avail")


def total_ram() -> int | None:
    """Bytes of RAM in the PC (None outside Windows)."""
    return _memory_status("total")


def default_jobs(cpus: int | None = None, ram: int | None = None) -> int:
    """Worker processes: one per logical CPU, as many as WORKER_RAM each fits in the PC's
    RAM. More than one per core still helps: 32 cars converted in 374 s with 8 workers,
    345 s with 12 and 323 s with 16 on an 8-core, 16-thread PC (2026-10-30). With the job
    pool on, a new worker also waits until its RAM budget has WORKER_RAM (jobpool.budget),
    so other programs' and the test VMs' memory is left alone."""
    cpus = cpus if cpus is not None else os.cpu_count()
    ram = ram if ram is not None else total_ram()
    jobs = max(1, cpus or 2)
    return max(1, min(jobs, ram // WORKER_RAM)) if ram else jobs


def render_jobs(jobs: int, free: int | None = None) -> int:
    """Garage-picture render processes for `jobs`: at most as many as RENDER_RAM each fits in
    the RAM free when the gui step starts."""
    free = free if free is not None else free_ram()
    return max(1, min(jobs, free // RENDER_RAM)) if free else max(1, jobs)


def lint_jobs(jobs: int, free: int | None = None) -> int:
    """upvh lint-many processes for `jobs`: at most as many as LINT_RAM each fits in the RAM
    free when the lint starts. Each reads the whole archive first, so more processes add
    that once more each, but the cars' lints spread: the 573 cars of a full build linted in
    73 s with 4 processes, 42 s with 9 and 39 s with 16 (2026-10-30)."""
    free = free if free is not None else free_ram()
    return max(1, min(jobs, free // LINT_RAM)) if free else max(1, jobs)


def _memory_status(name: str) -> int | None:
    """A field of GlobalMemoryStatusEx ("avail", "total": bytes), or None outside Windows."""
    from dsfforza.build import _win32

    return _win32.memory_status(name)


def lower_priority() -> None:
    """This process at Idle priority (workers are started that way too)."""
    gentle.set_idle()
    gentle.apply()  # out/gentle: Idle job object for children + 2-worker cap (src/dsfforza/build/gentle.py)


def emit(progress, event: str, **data) -> None:
    """Report a build event to `progress` (args.progress, set by a caller such as
    src/dsfforza/build/install.py; None from the command line). Events: plan, convert,
    car_start, car_retry, car_done, pool_wait (why cars wait for the job pool, or None),
    verify, merge, lint, gui, gui_log, packages, packages_failed, done."""
    if progress is not None:
        progress(event, **data)


def port_car_args(argv: list[str]) -> argparse.Namespace:
    """port_car.py's own options parsed from argv (so the batch takes all of them
    and their defaults)."""
    from dsfforza.build import port_car

    return port_car.build_parser().parse_args(argv)


# The environment port_batch starts its workers with (run_workers). numpy's OpenBLAS
# splits work over its threads and adds the parts up in an order that can vary from run
# to run, so a car converted twice could come out a few hundred bytes different (vertex
# positions, a texture; BMW_Z4_11: three runs, three different chunks; one thread: the
# same chunk). One thread each: the workers are the parallelism.
WORKER_ENV = {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
