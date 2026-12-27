"""Single-car conversion, failure classification, retries and worker lifetime."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
import traceback
from pathlib import Path

from dsfforza.build.port_batch.runtime import lower_priority, port_car_args

CAUSES = (
    ("not a car on the discs", "not on the discs"),
    ("not on the", "not on the discs"),
    ("missing cached carbin", "extraction"),
    ("no main carbin", "extraction"),
    ("over the size limits", "size limits"),
    ("interior entry is over", "size limits"),
    ("no usable host", "no usable host"),
    ("UID counter out of range", "too many resources (UID counter)"),
    ("duplicate", "UID clash"),
    ("MemoryError", "out of memory"),
)


def _collapse_accel_frames(text: str) -> str:
    # The root package has no convert/ prefix. Keep _accel/damage.py distinct
    # from convert/damage.py both for the cause and for the --damage retry.
    import re

    return re.sub(r"(dsfforza[\\/]_accel)[\\/]\w+\.py", r"\1.py", text)


def cause_of(text: str) -> str:
    """A short failure cause: a known message, else "<dsfforza module>: <exception>"
    from the innermost frame in src/dsfforza/ of the traceback (a package's submodule counts
    as the package: convert/damage/plan.py is damage.py)."""
    import re

    for needle, cause in CAUSES:
        if needle in text:
            return cause
    text = _collapse_accel_frames(text)
    frames = re.findall(r'dsfforza[\\/](?:\w+[\\/])?(\w+)(?:[\\/]\w+)?\.py", line \d+', text)
    frames = [f for f in frames if f not in ("vehicle_mesh", "chnk")] or frames  # the step, not a helper
    error = re.findall(r"^(\w+(?:Error|Exception|Exit)):", text, re.M)
    if frames:
        return f"{frames[-1]}.py: {error[-1] if error else 'error'}"
    return "conversion error"


def fallback_for(report: dict, options: list[str]) -> tuple[list[str], str] | None:
    """Options for one retry after a failure that a lesser build avoids: without
    --damage when src/dsfforza/convert/damage/ failed, with --no-cockpit (the host's interior)
    when src/dsfforza/convert/cockpit/ or the cockpit carbin failed. None: no retry, also for a
    worker that timed out or died without a report (its "error" is the log tail,
    which names every step the car got through, so it says nothing about the cause)."""
    if report.get("cause") in WORKER_DEATHS:
        return None
    import re

    text = _collapse_accel_frames((report.get("traceback") or "") + (report.get("error") or ""))
    if re.search(r"damage(?:[\\/]\w+)?\.py", text) and "--damage" in options:
        out, skip = [], False
        for o in options:
            if skip:
                skip = False
                if o in ("panels", "hull"):
                    continue
            if o == "--damage":
                skip = True
                continue
            out.append(o)
        return out, "without --damage (src/dsfforza/convert/damage.py failed)"
    if ("cockpit" in text.lower()) and "--no-cockpit" not in options:
        return options + ["--no-cockpit"], "with the host's interior (--no-cockpit; the Forza cockpit failed)"
    if (
        re.search(r"engine_sound(?:[\\/]\w+)?\.py", text) or "forza_audio.py" in text
    ) and "--no-forza-sound" not in options:
        return options + ["--no-forza-sound"], "with the host's sound (--no-forza-sound; the Forza sound failed)"
    return None


def worker(job_path: Path) -> int:
    """Build one car: write work/<media>.chnk (the three VEHC entries) and
    work/<media>.json (report). Exit code 0 on success."""
    # The web builder overrides this package hook before calling worker().
    from dsfforza.build.port_batch import lower_priority

    lower_priority()
    job = json.loads(job_path.read_text(encoding="utf-8"))
    os.environ["DSF_GAME_DIR"] = job["game_dir"]
    out_chunk, out_report = Path(job["chunk"]), Path(job["report"])
    started = time.time()
    lines: list[str] = []

    def log(text=""):
        print(text, flush=True)
        lines.append(str(text))

    report = {"media": job["media"], "game": job["game"], "spool_id": job["spool_id"], "ok": False}
    try:
        from dsfforza.build import clone_vehicle, port_car
        from dsfforza.build.forza_roster import Source
        from dsfforza.formats.chnk import read_root, write_chunk

        dsf = Path(job["dsf"])
        args = port_car_args(
            [
                "--dsf",
                str(dsf),
                "--out",
                str(out_chunk.with_suffix(".unused.sp")),
                "--car",
                f"{job['media']}@{job['game'].lower()}",
                "--cache",
                job["cache"],
            ]
            + job["port_options"]
        )
        source = Source(**job["source"])
        if getattr(args, "cache_only", False):
            from dsfforza.build import fm4_dlc

            fm4_dlc.disable()
            isos = []
        else:
            isos = [Path(p) for p in job["isos"]]
        # Warm long-lived read-only vanilla caches (archive root, interior glass donors)
        # before prepare_car allocates per-car objects so persistent Python objects pack
        # into initial pymalloc arenas instead of pinning mid-car sparse arenas.
        with dsf.open("rb") as stream:
            root = read_root(stream)
            if not args.no_cockpit:
                from dsfforza.convert import glass as _glass

                for _d in _glass.donor_library(stream).sets:
                    _ = _d.rim
        from dsfforza.convert import paint as _paint

        _paint.grade_lut()
        prep = port_car.prepare_car(args, source, job["media"], isos, log)
        host, sound = prep.host, prep.sound
        with dsf.open("rb") as stream:
            # The one parse of the vanilla archive this worker makes: the dials' and paints'
            # lookups share it (chnk.read_root); the conversion copies what it changes.
            root = read_root(stream)
            entries = root.entries
            nonr_limit, mdxn_max = port_car.build_limits(stream, entries, args)
            names = {s: entries[i].name for s, i, k in clone_vehicle.sslp_records(stream, entries) if k == 0}
            if job.get("sound_dir"):
                args.forza_sound_dir = Path(job["sound_dir"])
            args.probe_attempts = job.get("probe_attempts")
            clones, built = port_car.convert_car(
                stream, entries, prep, job["spool_id"], args, nonr_limit, mdxn_max, names, isos, log
            )
            temp = out_chunk.with_suffix(".tmp")
            with temp.open("wb") as out:
                write_chunk(out, stream, clones, root.version)
            Path(temp).replace(out_chunk)
        report.update(
            {
                "ok": True,
                "host": host,
                "host_name": names[host],
                "sound": sound,
                "entry": {
                    **port_car.car_entry(
                        job["media"],
                        job["year"],
                        job["games"],
                        source,
                        args.cache,
                        job["spool_id"],
                        host,
                        names[host],
                        built,
                        isos=isos,
                    ),
                    **({"batch_fallback": job["fallback"]} if job.get("fallback") else {}),
                },
                "port_args": {k: (str(v) if isinstance(v, Path) else v) for k, v in vars(args).items()},
            }
        )
    except BaseException as error:  # noqa: BLE001 - SystemExit from port_car included: the car's report holds it
        text = f"{type(error).__name__}: {error}"
        report.update(
            {
                "error": text,
                "cause": cause_of(text + "\n" + traceback.format_exc()),
                "traceback": traceback.format_exc()[-4000:],
            }
        )
        log(text)
    report["seconds"] = round(time.time() - started, 1)
    # Atomic: a worker killed while writing (timeout) must not leave half a report.
    temp = out_report.with_suffix(".json.tmp")
    temp.write_text(json.dumps(report, indent=1, default=str) + "\n", encoding="utf-8")
    Path(temp).replace(out_report)
    return 0 if report["ok"] else 1


WORKER_DEATHS = ("timeout", "worker crash")


def worker_report(work: Path, media: str, code: int | None) -> dict:
    """The report the worker wrote, or a failure with its log tail when it timed out
    (code None) or died without writing one (or left one that doesn't parse)."""
    report_path = work / f"{media}.json"
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if isinstance(report, dict) and "ok" in report:
            return report
    except (OSError, ValueError):
        pass
    report_path.unlink(missing_ok=True)
    try:
        tail = (work / f"{media}.log").read_text(encoding="utf-8", errors="replace")[-1500:]
    except OSError:
        tail = ""
    return {
        "media": media,
        "ok": False,
        "cause": "timeout" if code is None else "worker crash",
        "error": f"exit code {code}; log tail: {tail}",
    }


WORKER_RECYCLE_JOBS = 64
WORKER_RECYCLE_BYTES = 500 << 20
WORKER_GC_BYTES = 350 << 20  # run Gen-2 GC between cars only when private bytes exceed this
GLASS_DONOR_KEEP = 64  # cap cached immutable vanilla glass donors per persistent worker


def _self_private_bytes() -> int:
    """Current process private bytes (PagefileUsage on Windows), or 0 if unavailable."""
    from dsfforza.build import _win32

    return _win32.self_private_bytes()


def _prewarm_worker_imports() -> None:
    """Import converter modules before Car #1 so long-lived module objects pack into the
    initial pymalloc arenas rather than pinning sparse arenas allocated mid-car."""
    for name in (
        "dsfforza.build.port_car",
        "dsfforza.build.host_select",
        "dsfforza.convert.forza2dsf",
        "dsfforza.convert.cockpit",
        "dsfforza.convert.damage",
        "dsfforza.convert.lights",
        "dsfforza.convert.plates",
        "dsfforza.convert.glass",
        "dsfforza.convert.engine_sound",
        "dsfforza.convert.trim_art",
        "dsfforza.convert.cutout",
        "dsfforza.convert.digital_dash",
        "dsfforza.convert.paint",
        "dsfforza.convert.exhaust",
        "dsfforza.build.handling_dsf",
    ):
        with contextlib.suppress(ImportError):
            __import__(name)


def _trim_chnk_roots(chnk_mod) -> None:
    """Keep read-only vanilla dngvehicles.sp entries (>=1 MiB lazy roots that still exist) in
    chnk._ROOTS so persistent workers never re-parse the 483 MiB vanilla archive between cars."""
    roots = getattr(chnk_mod, "_ROOTS", None)
    if not isinstance(roots, dict):
        return
    for k in list(roots):
        is_vanilla = (
            isinstance(k, tuple)
            and len(k) == 3
            and isinstance(k[0], str)
            and isinstance(k[1], int)
            and k[1] >= (1 << 20)
            and Path(k[0]).name.lower() == "dngvehicles.sp"
            and Path(k[0]).exists()
        )
        if not is_vanilla:
            roots.pop(k, None)


def _trim_glass_donors(gl) -> None:
    """Preserve immutable vanilla host glass donors up to GLASS_DONOR_KEEP; clear synthetic entries."""
    lib = getattr(gl, "_LIBRARY", None)
    if not isinstance(lib, dict):
        clear_fn = getattr(gl, "clear_loaded", None)
        if clear_fn is not None:
            clear_fn()
        return
    for _, interiors, _, loaded in lib.values():
        if not interiors:
            loaded.clear()
        elif len(loaded) > GLASS_DONOR_KEEP:
            for old_key in list(loaded)[: len(loaded) - GLASS_DONOR_KEEP]:
                loaded.pop(old_key, None)


def _clear_car_caches() -> None:
    """Drop per-car module caches between cars in a persistent worker so RAM stays flat,
    while keeping immutable vanilla archive/template caches warm across cars."""
    import sys as _sys

    for mod_name, attrs in (
        ("dsfforza.formats.carbin", ("_POOL_ARRAYS",)),
        ("dsfforza.convert.forza2dsf.vertices", ("_ao_valid", "_body_sky_cache")),
        (
            "dsfforza.convert.forza2dsf.wheels",
            ("_wheel_sky_cache", "_VOXEL_UV_CACHE", "_rim_rings_cache", "_ROTOR_TRIS_CACHE"),
        ),
        ("dsfforza.convert.forza2dsf.car", ("_FIT_CACHE",)),
        ("dsfforza.convert.forza_materials", ("_DECODED",)),
        ("dsfforza.convert.trim_art", ("_OCCLUDER_CACHE",)),
        ("dsfforza.build.host_select", ("_CARBIN_DOORS_CACHE", "_CARBIN_DOORS_BY_PATH")),
    ):
        mod = _sys.modules.get(mod_name)
        if mod is None:
            continue
        for attr in attrs:
            cache = getattr(mod, attr, None)
            if isinstance(cache, dict):
                cache.clear()
    if (vert_mod := _sys.modules.get("dsfforza.convert.forza2dsf.vertices")) is not None:
        bvh_cache = getattr(vert_mod, "_BVH_CACHE", None)
        if isinstance(bvh_cache, dict):
            for _, bvh in list(bvh_cache.values()):
                bvh.close()
            bvh_cache.clear()
    if (chnk_mod := _sys.modules.get("dsfforza.formats.chnk")) is not None:
        _trim_chnk_roots(chnk_mod)
    if (hs := _sys.modules.get("dsfforza.build.host_select")) is not None:
        fn = getattr(hs, "_carbin_doors", None)
        if fn is not None and hasattr(fn, "cache_clear"):
            fn.cache_clear()
    if (gl := _sys.modules.get("dsfforza.convert.glass")) is not None:
        _trim_glass_donors(gl)
    if (pt := _sys.modules.get("dsfforza.convert.paint")) is not None:
        sa = getattr(pt, "swatch_albedo", None)
        if sa is not None and hasattr(sa, "cache_clear"):
            sa.cache_clear()


def _run_worker_job(job_path: Path, log_path: Path) -> int:
    """Run worker(job_path) with stdout/stderr redirected into log_path (used by _worker_loop)."""
    import gc

    with log_path.open("w", encoding="utf-8") as log_file:
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout = log_file
        sys.stderr = log_file
        try:
            return worker(job_path)
        finally:
            log_file.flush()
            sys.stdout = old_out
            sys.stderr = old_err
            _clear_car_caches()
            if _self_private_bytes() > WORKER_GC_BYTES:
                gc.collect()


def worker_loop() -> int:
    """Persistent worker process: reads '<job_path>\\t<log_path>' lines from stdin, runs
    worker() for each car while keeping imports, the parsed vanilla archive and read-only
    vanilla caches warm in memory, and writes 'DONE <code> <private_bytes>' to stdout."""
    lower_priority()
    _prewarm_worker_imports()
    ctrl_out = sys.stdout
    for raw in sys.stdin:
        line = raw.rstrip("\r\n")
        if not line:
            continue
        job_s, _, log_s = line.partition("\t")
        code = _run_worker_job(Path(job_s), Path(log_s))
        ctrl_out.write(f"DONE {code} {_self_private_bytes()}\n")
        ctrl_out.flush()
    return 0


def start_failure(job: dict, error: OSError) -> dict:
    """The report of a car whose worker process could not start."""
    return {
        "media": job["media"],
        "spool_id": job["spool_id"],
        "ok": False,
        "cause": "worker crash",
        "error": f"could not start: {error}",
    }


def finished_report(work: Path, job: dict, code: int | None, started: float) -> dict:
    """The report of a job's worker that ended (code None: stopped at WORKER_TIMEOUT):
    worker_report, with the job's spool ID when it gives none, the seconds of every try of
    the car, and for a retry its fallback and the first try's error and cause."""
    report = worker_report(work, job["media"], code)
    report.setdefault("spool_id", job["spool_id"])
    report["seconds"] = round(time.time() - started, 1) + job.get("seconds_before", 0)
    if job.get("fallback"):  # a retry, which is never retried again (retry_job)
        report.update(
            {
                "fallback": job["fallback"],
                "first_error": job.get("first_error"),
                "first_cause": job.get("first_cause"),
            }
        )
    return report


def retry_job(job: dict, report: dict, work: Path) -> dict | None:
    """The job to run again after its car failed, with fallback_for's options, or None: the
    car built, the job was a retry or a --verify-reuse check already, or no fallback helps.
    The failed try's work files are kept as work/<media>.first-try.*."""
    if report.get("ok") or job.get("fallback") or job.get("verify"):
        return None
    retry = fallback_for(report, job["port_options"])
    if not retry:
        return None
    options, why = retry
    media = job["media"]
    for ext in ("json", "log"):  # a crashed worker leaves no report
        if (work / f"{media}.{ext}").exists():
            (work / f"{media}.{ext}").replace(work / f"{media}.first-try.{ext}")
    return {
        **job,
        "port_options": options,
        "fallback": why,
        "first_error": report.get("error"),
        "first_cause": report.get("cause"),
        "seconds_before": report["seconds"],
    }
