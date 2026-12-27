"""Schedule persistent and one-shot conversion workers through the job pool."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from dsfforza import REPO
from dsfforza.build import gentle
from dsfforza.build.port_batch._worker import (
    WORKER_RECYCLE_BYTES,
    WORKER_RECYCLE_JOBS,
    finished_report,
    retry_job,
    start_failure,
)
from dsfforza.build.port_batch.runtime import WORKER_ENV, WORKER_RAM, WORKER_TIMEOUT, emit


def say_pool_wait(why: dict, said: dict, log, progress) -> dict:
    """Why run_workers' cars wait for the job pool, or that one went past its RAM budget
    (jobpool.try_acquire's `why`; #654: a silent wait at 0 cars looked like a hang): to the
    install display as its figures change (a pool_wait event; text None: nothing to say), and
    to the log when its kind changes. Returns what was said, for the next call."""
    from dsfforza.build import jobpool

    reason = why.get("reason")
    text = jobpool.wait_text(why) if reason else None
    if text != said.get("text"):
        emit(progress, "pool_wait", text=text, reason=reason)
    if reason is not None and reason != said.get("reason"):
        log(f"  job pool: {text} (uv run dsff jobpool status)")
    return {"text": text, "reason": reason}


class _PoolWorker:
    """One persistent _worker_loop subprocess managed by run_workers."""

    def __init__(self, flags: int, wake=None) -> None:
        import queue
        import threading

        self.proc = subprocess.Popen(
            [sys.executable, "-m", "dsfforza.build.port_batch", "_worker_loop"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            creationflags=flags,
            cwd=str(REPO),
            env={**os.environ, "PYTHONUNBUFFERED": "1", **WORKER_ENV},
        )
        self.jobs_done = 0
        self.last_private_bytes = 0
        self._done: queue.Queue[tuple[int, int] | None] = queue.Queue()
        self._wake = wake
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            if line.startswith("DONE "):
                parts = line.split()
                try:
                    code = int(parts[1])
                    priv = int(parts[2]) if len(parts) > 2 else 0
                    self._done.put((code, priv))
                except (ValueError, IndexError):
                    self._done.put((1, 0))
                if self._wake is not None:
                    self._wake.set()
        self._done.put(None)  # EOF: process exited
        if self._wake is not None:
            self._wake.set()

    def send(self, job: dict, work: Path) -> None:
        job_path = work / f"{job['media']}.job.json"
        job_path.write_text(json.dumps(job, indent=1), encoding="utf-8")
        log_path = work / f"{job['media']}.log"
        assert self.proc.stdin is not None
        self.proc.stdin.write(f"{job_path}\t{log_path}\n")
        self.proc.stdin.flush()

    def poll_done(self) -> tuple[bool, int | None]:
        """(finished, exit_code); exit_code is None if the process died before DONE."""
        import queue

        try:
            item = self._done.get_nowait()
        except queue.Empty:
            if self.proc.poll() is not None:
                return True, self.proc.returncode or 1
            return False, None
        if item is None:
            self.proc.wait()
            return True, self.proc.returncode or 1
        code, priv = item
        self.jobs_done += 1
        self.last_private_bytes = priv
        return True, code

    def should_recycle(self) -> bool:
        return self.jobs_done >= WORKER_RECYCLE_JOBS or self.last_private_bytes > WORKER_RECYCLE_BYTES

    def alive(self) -> bool:
        return self.proc.poll() is None

    def close(self) -> None:
        if self.proc.stdin is not None:
            with contextlib.suppress(OSError):
                self.proc.stdin.close()
        try:
            self.proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()

    def kill(self) -> None:
        self.proc.kill()
        self.proc.wait()


class _OneShotWorker:
    """Adapter wrapping start_worker() with the same lifecycle interface as _PoolWorker."""

    def __init__(self, job: dict, work: Path, flags: int) -> None:
        self.proc, self._log_file = start_worker(job, work, flags)

    def poll_done(self) -> tuple[bool, int | None]:
        code = self.proc.poll()
        if code is None:
            return False, None
        self._log_file.close()
        return True, code

    def should_recycle(self) -> bool:
        return True

    def alive(self) -> bool:
        return False

    def close(self) -> None:
        self._log_file.close()

    def kill(self) -> None:
        self.proc.kill()
        self.proc.wait()
        self._log_file.close()


def _close_idle(idle: list[_PoolWorker]) -> None:
    while idle:
        idle.pop().close()


def _take_idle_worker(idle: list[_PoolWorker], flags: int, wake=None) -> _PoolWorker:
    while idle:
        cand = idle.pop()
        if cand.alive():
            return cand
        cand.close()
    return _PoolWorker(flags, wake=wake)


def _reap_workers(running, slots, idle, pending, jobs_by_media, results, work, log, progress, parallel=0) -> None:
    from dsfforza.build import jobpool

    for media, (pw, started) in list(running.items()):
        done, code = pw.poll_done()
        timed_out = not done and time.time() - started >= WORKER_TIMEOUT
        if not done and not timed_out:
            continue
        del running[media]
        slot = slots.pop(media)
        reused_slot = False
        try:
            if timed_out:
                pw.kill()
                code = None
            elif (
                isinstance(pw, _PoolWorker)
                and pw.alive()
                and pending
                and not pw.should_recycle()
                and (parallel <= 0 or len(running) < parallel)
                and jobpool.can_reuse(slot, pending[0]["media"])
            ):
                nxt = pending.pop(0)
                try:
                    pw.send(nxt, work)
                    running[nxt["media"]] = (pw, time.time())
                    slots[nxt["media"]] = slot
                    reused_slot = True
                    log(f"  start {nxt['media']} (ID {nxt['spool_id']}); {len(running)} running, {len(pending)} queued")
                    emit(
                        progress,
                        "car_start",
                        media=nxt["media"],
                        spool_id=nxt["spool_id"],
                        fallback=nxt.get("fallback"),
                        verify=bool(nxt.get("verify")),
                    )
                except OSError as error:
                    pw.kill()
                    results[nxt["media"]] = start_failure(nxt, error)
                    log(f"  FAILED to start {nxt['media']}: {error}")
                    emit(progress, "car_done", media=nxt["media"], report=results[nxt["media"]], log=None)
            elif pw.alive() and pending and not pw.should_recycle():
                idle.append(pw)
            else:
                pw.close()
        finally:
            if not reused_slot:
                slot.release()
        job = jobs_by_media[media]
        report = finished_report(work, job, code, started)
        retry = retry_job(job, report, work)
        if retry is not None:
            jobs_by_media[media] = retry
            pending.append(retry)
            log(f"  retry {media} {retry['fallback']}")
            emit(progress, "car_retry", media=media, why=retry["fallback"], cause=report.get("cause"))
            continue
        results[media] = report
        state = "ok" if report.get("ok") else f"FAILED ({report.get('cause')}: {report.get('error', '')[:160]})"
        log(
            f"  done  {media} in {report['seconds']:.0f} s: {state}"
            + (f" ({job['fallback']})" if job.get("fallback") else "")
        )
        emit(progress, "car_done", media=media, report=report, log=str(work / f"{media}.log"))


def run_workers(jobs: list[dict], work: Path, parallel: int, log=print, progress=None) -> dict[str, dict]:
    """Run conversion workers for `jobs`, at most `parallel` at once, Idle priority,
    each on a slot of the machine's job pool (src/dsfforza/build/jobpool.py). Multi-car
    batches reuse persistent `_worker_loop` processes (closing idle workers whenever no slot
    or queued car remains); single-car runs use a one-shot `_worker` process. A worker that
    can't start, times out or dies is a failed car, not a failed batch."""
    import threading

    from dsfforza.build import jobpool

    persistent = len(jobs) > 1
    pending = list(jobs)
    jobs_by_media = {j["media"]: j for j in jobs}
    running: dict[str, tuple[_PoolWorker | _OneShotWorker, float]] = {}
    idle: list[_PoolWorker] = []
    slots: dict[str, jobpool.Slot] = {}
    results: dict[str, dict] = {}
    flags = gentle.creation_flags(gentle.IDLE if os.name == "nt" else 0)
    wake = threading.Event() if persistent else None
    said: dict = {}
    try:
        while pending or running:
            while pending and len(running) < parallel:
                why: dict = {}
                slot = jobpool.try_acquire(pending[0]["media"], WORKER_RAM, child=True, why=why)
                if slot is not None or not running:
                    said = say_pool_wait(why, said, log, progress)
                if slot is None:
                    break
                job = pending.pop(0)
                pw: _PoolWorker | _OneShotWorker | None = None
                try:
                    if persistent:
                        pw = _take_idle_worker(idle, flags, wake=wake)
                        pw.send(job, work)
                    else:
                        pw = _OneShotWorker(job, work, flags)
                except OSError as error:
                    slot.release()
                    if pw is not None:
                        pw.kill()
                    results[job["media"]] = start_failure(job, error)
                    log(f"  FAILED to start {job['media']}: {error}")
                    emit(progress, "car_done", media=job["media"], report=results[job["media"]], log=None)
                    continue
                jobpool.adopt(slot, pw.proc)
                running[job["media"]] = (pw, time.time())
                slots[job["media"]] = slot
                log(f"  start {job['media']} (ID {job['spool_id']}); {len(running)} running, {len(pending)} queued")
                emit(
                    progress,
                    "car_start",
                    media=job["media"],
                    spool_id=job["spool_id"],
                    fallback=job.get("fallback"),
                    verify=bool(job.get("verify")),
                )
            # Close any idle worker that could not be re-dispatched (no pending car, at the
            # parallel cap, or pool denied a slot due to a VM hold/contraction/queue, #1072)
            # so Windows immediately reclaims its working set.
            if idle:
                _close_idle(idle)
            if wake is not None and running:
                wake.wait(timeout=0.05)
                wake.clear()
            else:
                time.sleep(0.02)
            _reap_workers(running, slots, idle, pending, jobs_by_media, results, work, log, progress, parallel=parallel)
    finally:
        _close_idle(idle)
        for pw, _ in running.values():
            pw.kill()
        for slot in slots.values():
            slot.release()
        jobpool.leave_queue()
    return results


def start_worker(job: dict, work: Path, flags: int) -> tuple[subprocess.Popen, object]:
    """Start the worker process of one job: work/<media>.job.json is its job, work/<media>.log
    its output. Returns (the process, its open log file); OSError when it can't start."""
    job_path = work / f"{job['media']}.job.json"
    job_path.write_text(json.dumps(job, indent=1), encoding="utf-8")
    log_file = (work / f"{job['media']}.log").open("w", encoding="utf-8")
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "dsfforza.build.port_batch", "_worker", str(job_path)],
            stdout=log_file,
            stderr=subprocess.STDOUT,
            creationflags=flags,
            cwd=str(REPO),
            env={**os.environ, "PYTHONUNBUFFERED": "1", **WORKER_ENV},
        )
    except OSError:
        log_file.close()
        raise
    return proc, log_file
