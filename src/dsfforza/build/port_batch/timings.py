"""Schedule long conversions first and remember their durations and attempts."""

from __future__ import annotations

import json
from pathlib import Path

from dsfforza import REPO
from dsfforza.build import _fs

SECONDS_CACHE = REPO / "out" / "cache" / "car-seconds.json"


def _car_key(job_or_report: dict) -> str:
    return f"{job_or_report['media']}@{job_or_report.get('game', '')}".lower()


def longest_first(jobs: list[dict], cache: Path | None = None) -> list[dict]:
    """The jobs, the cars that took longest in earlier builds first (SECONDS_CACHE; a car
    never built counts as the median), so no long car starts last and runs on alone
    while the other workers idle: 20 cars on 8 workers finish about 13% sooner. The
    order changes nothing in a car's output, and the merge sorts by ID."""
    seconds = read_cache(cache or SECONDS_CACHE)
    known = sorted(v for v in (seconds.get(_car_key(j)) for j in jobs) if isinstance(v, int | float))
    if not known:
        return list(jobs)
    median = known[len(known) // 2]
    return sorted(jobs, key=lambda j: -seconds.get(_car_key(j), median))  # stable: list order among equals


ATTEMPTS_CACHE = REPO / "out" / "cache" / "car-attempts.json"


def remembered_attempts(job: dict, cache: Path | None = None) -> int | None:
    """How many conversion attempts the job's car took in an earlier build (remember_attempts),
    or None: port_car.build_car converts the attempts before that one's full entry alone."""
    try:
        return read_cache(cache or ATTEMPTS_CACHE).get(_car_key(job))
    except AttributeError:  # not a JSON object
        return None


def remember_attempts(reports, cache: Path | None = None) -> None:
    """Keep how many attempts each built car took (port_car.build_car's size retries), for
    the cars whose retries were all of the full entry (a later build's size checks only
    look at it); forget the rest. Of 573 cars, KOE_CCXR_09 retries (4 attempts)."""
    changes = {}
    for r in reports:
        if not (r.get("ok") and r.get("game")):
            continue
        attempts = (r.get("entry") or {}).get("attempts") or []
        retried = len(attempts) > 1 and all(set(a.get("problems", {})) <= {"0"} for a in attempts)
        changes[_car_key(r)] = len(attempts) if retried else None
    path = cache or ATTEMPTS_CACHE
    known = read_cache(path)
    updated = {k: v for k, v in {**known, **changes}.items() if v}
    if updated != known:
        write_cache(path, updated)


def remember_seconds(reports, cache: Path | None = None) -> None:
    """Keep how long each car that built took, for longest_first."""
    new = {_car_key(r): r["seconds"] for r in reports if r.get("ok") and r.get("seconds") and r.get("game")}
    if not new:
        return
    path = cache or SECONDS_CACHE
    seconds = read_cache(path)
    seconds.update(new)
    write_cache(path, seconds)


def read_cache(path: Path) -> dict:
    """A cache of earlier builds (SECONDS_CACHE, ATTEMPTS_CACHE): its JSON, {} when it is
    missing or unreadable."""
    return _fs.read_json(path, {})


def write_cache(path: Path, data: dict) -> None:
    """Write a cache of earlier builds, sorted by key. Not writing it is only a note: the
    caches steer how a later build runs (its order, a car's first attempt), not what it makes."""
    try:
        _fs.write_atomic(path, json.dumps(dict(sorted(data.items())), indent=0).encode(), keep_if_locked=True)
    except OSError as error:
        print(f"note: {path.name} not written: {error}")
