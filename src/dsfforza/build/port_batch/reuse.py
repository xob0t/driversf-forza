"""Take matching conversions from earlier builds or the car store."""

from __future__ import annotations

import io
import json
import os
import struct
from pathlib import Path

from dsfforza.build import _fs, builder_version, carstore
from dsfforza.build.carstore import WORK_FILES
from dsfforza.build.port_batch.outputs import gui_isos
from dsfforza.build.port_batch.pool import run_workers
from dsfforza.build.port_batch.runtime import emit


def name_list(names: list[str], limit: int) -> str:
    """The first `limit` names, comma-separated, and ", ..." when there are more."""
    return ", ".join(names[:limit]) + (", ..." if len(names) > limit else "")


STORE = "car store"  # Reuse.taken_from for a car taken from the car store


class Reuse:
    """build --reuse DIR: a car an earlier build in DIR made is copied instead of converted
    when the reuse rule holds (src/dsfforza/build/builder_version.py: the same builder
    version, media and options, and own source; its work/<media>.job.json records them),
    under any target spool ID. --verify-reuse N converts N of the reused cars again and
    stops the build if any comes out different. --reuse may be given more than once: each
    car is taken from the first build that has a matching copy of it (src/dsfforza/build/
    install.py passes the last finished build and an interrupted one). After them, the car
    store every worktree shares (`store`, src/dsfforza/build/carstore.py), by the same rule."""

    def __init__(self, args, work: Path, store=None):
        given = args.reuse if isinstance(args.reuse, list | tuple) else [args.reuse] if args.reuse else []
        self.sources = [Path(s) for s in given]
        self.store = store
        for source in self.sources:
            if not (source / "work").is_dir():
                raise SystemExit(f"--reuse {source}: no work/ folder there")
            if (source / "work").resolve() == work.resolve():
                raise SystemExit("--reuse names this build's own --out (use --resume for that)")
        self.source = self.sources[0] if self.sources else None
        self.work = work
        # --verify-reuse: default 2 with --reuse, none for store hits alone (a store hit is
        # an earlier build of the same commit, on this PC; --verify-reuse N asks for N).
        count = getattr(args, "verify_reuse", None)
        self.verify_count = count if count is not None else (2 if self.sources else 0)
        self.seed = getattr(args, "verify_seed", None)
        self.taken: dict[str, dict] = {}
        self.taken_from: dict[str, str] = {}  # media -> the build it was taken from
        self.rebuilt: dict[str, str] = {}
        self.verified: dict[str, str] = {}
        self.mismatch: dict = {}  # --verify-mismatch rebuild: what a mismatch replaced (record())

    def decide_from(self, job: dict) -> tuple[Path | carstore.Entry | None, str]:
        """First reusable build or store entry, else the first reason we need to rebuild."""
        media = job["media"]
        first_why = None
        for source in self.sources:
            old = source / "work"
            report = _fs.read_json(old / f"{media}.json")
            why = "not built there"
            if isinstance(report, dict) and report.get("ok") and (old / f"{media}.chnk").exists():
                why = builder_version.why_not(_fs.read_json(old / f"{media}.job.json"), job)
                if why is None:
                    return source, ""
            first_why = first_why or why
        if self.store is not None:
            entry, why = self.store.find(job)
            if entry is not None:
                return entry, ""
            first_why = first_why or why
        return None, first_why or "not built there"

    def take(self, job: dict) -> dict | None:
        """Copy the car's earlier output into this build's work/ (and sound/) if it can be
        reused; returns its report."""
        source, why = self.decide_from(job)
        media = job["media"]
        if source is None:
            self.rebuilt[media] = why
            return None
        sound_dir = Path(job["sound_dir"])
        if isinstance(source, Path):
            report = carstore.take_car(source, media, self.work, sound_dir)
            origin = str(source)
        else:
            report = self.store.take(source, self.work, sound_dir)
            origin = STORE
        if report is None:
            self.rebuilt[media] = f"{origin}: incomplete copy"
            return None
        report = refresh_entry(report, job)
        self._keep_report(media, report)
        self.taken[media] = report
        self.taken_from[media] = origin
        return {**report, "reused_from": origin}

    def _keep_report(self, media: str, report: dict) -> None:
        """Write the refreshed report to work/<media>.json (without transient new_id so its
        spool_id keeps matching work/<media>.chnk on disk for remerge/store/render_compare).
        The file taken is a hard link to the earlier build's (or the store's): a new file
        replaces the link rather than writing through it."""
        path = self.work / f"{media}.json"
        temp = path.with_suffix(".json.tmp")
        on_disk = {k: v for k, v in report.items() if k != "new_id"}
        temp.write_text(json.dumps(on_disk, indent=1, default=str) + "\n", encoding="utf-8")
        temp.replace(path)

    def summary(self) -> None:
        """Print how many cars are reused and from where, and why the others are built again
        (by reason)."""
        names = ", ".join([str(s) for s in self.sources] + ([f"the car store {self.store.root}"] if self.store else []))
        stored = sum(1 for m in self.taken if self.taken_from.get(m) == STORE)
        print(
            f"reuse from {names}: {len(self.taken)} cars reused"
            + (f" ({stored} from the store)" if self.store else "")
            + f", {len(self.rebuilt)} to build"
        )
        reasons: dict[str, list[str]] = {}
        for media, why in self.rebuilt.items():
            reasons.setdefault(why, []).append(media)
        for why, cars in sorted(reasons.items(), key=lambda kv: -len(kv[1])):
            print(f"  {why}: {len(cars)} ({name_list(cars, 6)})")

    def verify(self, jobs: list[dict], parallel: int, progress=None, on_mismatch: str = "stop") -> list[str]:
        """Convert a random few of the reused cars again into work/verify/ and require the
        same bytes. When any differs (or fails), on_mismatch "stop" raises SystemExit
        (before the merge: port_batch build, for developers); "rebuild" (dsff install, for
        players) keeps going: a car that came out different takes its fresh
        copy, and the cars to convert again are returned: the other reused cars of the
        builds the bad ones came from (a mismatch can't be pinned to its car: a missed
        input may be shared) and the ones whose fresh conversion failed."""
        import random
        import shutil

        if not self.verify_count or not self.taken:
            return []
        seed = self.seed if self.seed is not None else random.randrange(1 << 30)
        sample = random.Random(seed).sample(sorted(self.taken), min(self.verify_count, len(self.taken)))
        folder = self.work / "verify"
        folder.mkdir(exist_ok=True)
        by_media = {j["media"]: j for j in jobs}
        checks = []
        for media in sample:
            old = json.loads((self.work / f"{media}.job.json").read_text(encoding="utf-8"))
            for name in WORK_FILES:
                (folder / f"{media}.{name}").unlink(missing_ok=True)
            checks.append(
                {
                    **by_media[media],
                    "port_options": old.get("port_options", by_media[media]["port_options"]),  # after a fallback
                    "fallback": old.get("fallback"),
                    "verify": True,
                    "chunk": str(folder / f"{media}.chnk"),
                    "report": str(folder / f"{media}.json"),
                    "sound_dir": str(folder / "sound"),
                }
            )
        print(f"--verify-reuse: building {len(sample)} reused cars again (seed {seed}): {', '.join(sample)}")
        emit(progress, "verify", cars=sample)
        results = run_workers(checks, folder, parallel, progress=progress)
        bad = []
        for media in sample:
            new = folder / f"{media}.chnk"
            if not results.get(media, {}).get("ok") or not new.exists():
                self.verified[media] = "failed: " + str(results.get(media, {}).get("error", "no output"))[:200]
            elif not chunks_equal_id_neutral(new, self.work / f"{media}.chnk"):
                self.verified[media] = "DIFFERENT"
            else:
                self.verified[media] = "identical"
            if self.verified[media] != "identical":
                bad.append(f"{media} ({self.verified[media]})")
        if bad and on_mismatch != "rebuild":
            raise SystemExit(
                f"--verify-reuse (seed {seed}): {len(bad)} of {len(sample)} reused cars came out different when built "
                f"again: {'; '.join(bad)}. Either an input outside the reuse rule changed or the conversion isn't "
                f"repeatable (research/batch.md, 'Reuse'); build without --reuse."
            )
        if not bad:
            print(f"--verify-reuse: {len(sample)} of {len(sample)} identical")
            return []
        differ = [m for m in sample if self.verified[m] == "DIFFERENT"]
        failed = [m for m in sample if self.verified[m].startswith("failed")]
        for media in differ:  # the fresh copy replaces the reused one
            for name in WORK_FILES:
                (self.work / f"{media}.{name}").unlink(missing_ok=True)
                if (folder / f"{media}.{name}").exists():
                    (folder / f"{media}.{name}").replace(self.work / f"{media}.{name}")
            sound = Path(by_media[media]["sound_dir"]) / media
            shutil.rmtree(sound, ignore_errors=True)
            if (folder / "sound" / media).is_dir():
                shutil.move(str(folder / "sound" / media), str(sound))
            check = next(c for c in checks if c["media"] == media)
            job = {**by_media[media], "port_options": check["port_options"], "fallback": check["fallback"]}
            (self.work / f"{media}.job.json").write_text(json.dumps(job, indent=1), encoding="utf-8")
            self.taken.pop(media, None)
        sources = {self.taken_from.get(m) for m in differ + failed}
        redo = sorted(
            m
            for m in self.taken
            if m not in self.verified or self.verified[m] != "identical"
            if self.taken_from.get(m) in sources
        )
        for media in redo:
            self.taken.pop(media, None)
        self.mismatch = {
            "seed": seed,
            "different": differ,
            "failed": failed,
            "fresh_copies": differ,
            "converted_again": redo,
            "sources": sorted(s for s in sources if s),
        }
        print(
            f"--verify-reuse (seed {seed}): {'; '.join(bad)}: came out different when built again. "
            f"Using the fresh copies, and converting the {len(redo)} other cars reused from "
            f"{', '.join(self.mismatch['sources']) or 'there'} again (--verify-mismatch rebuild)."
        )
        emit(progress, "verify_mismatch", cars=bad, redo=redo)
        return redo

    def record(self) -> dict:
        """For batch-report.json (timings_s.reuse)."""
        return {
            "from": str(self.source) if self.sources else STORE,
            **(
                {
                    "store": str(self.store.root),
                    "from_store": sorted(m for m, s in self.taken_from.items() if s == STORE),
                }
                if self.store
                else {}
            ),
            **({"sources": [str(s) for s in self.sources]} if len(self.sources) > 1 else {}),
            "reused": sorted(self.taken),
            "rebuilt": self.rebuilt,
            "verified": self.verified,
            **({"verify_mismatch": self.mismatch} if self.mismatch else {}),
            "builder": builder_version.current(),
        }


def _normalize_chunk_id_bytes(raw: bytes) -> bytes | None:
    """Copy `raw` (a 3-VEHC car chunk) with the four u32 `clone_vehicle.ID_FIELDS` of VEHC 0
    zeroed in place; returns None when the file isn't a valid 3-VEHC CHNK holding one ID
    across all four fields."""
    from dsfforza.build.clone_vehicle import ID_FIELDS
    from dsfforza.formats import chnk

    try:
        with io.BytesIO(raw) as stream:
            root = chnk.read_chunk(stream, 0, depth=0)
            if len(root.entries) != 3 or any(e.tag != "VEHC" for e in root.entries):
                return None
            vehc0 = chnk.read_chunk(stream, root.entries[0].offset)
    except (ValueError, struct.error):
        return None
    offsets: list[tuple[str, int]] = []
    for _, entry in chnk.walk(vehc0.entries):
        rel = ID_FIELDS.get(entry.tag)
        if rel is None or entry.children is not None or rel + 4 > entry.size:
            continue
        offsets.append((entry.tag, entry.offset + rel))
    if sorted(tag for tag, _ in offsets) != sorted(ID_FIELDS):
        return None
    vals = {struct.unpack_from("<I", raw, off)[0] for _, off in offsets}
    if len(vals) != 1:
        return None
    buf = bytearray(raw)
    for _, off in offsets:
        buf[off : off + 4] = b"\0\0\0\0"
    return bytes(buf)


def chunks_equal_id_neutral(a: Path, b: Path) -> bool:
    """True when two car chunks are byte-for-byte identical, or differ only in the four
    `clone_vehicle.ID_FIELDS` of VEHC 0 (one consistent ID per chunk)."""
    raw_a, raw_b = a.read_bytes(), b.read_bytes()
    if raw_a == raw_b:
        return True
    if len(raw_a) != len(raw_b):
        return False
    norm_a = _normalize_chunk_id_bytes(raw_a)
    if norm_a is None:
        return False
    return norm_a == _normalize_chunk_id_bytes(raw_b)


ENTRY_FROM_JOB = ("name", "year", "games_available", "source", "cache")


def refresh_entry(report: dict, job: dict) -> dict:
    """A reused car's report with the manifest fields port_car.car_entry takes from the job
    and not from the conversion (ENTRY_FROM_JOB: its year and display name, the games it is
    on, its disc image's file name, the cache folder) set from this job: those aren't part
    of the reuse rule (builder_version.car_key), so they may differ from the build it was
    made in (the FM4 discs added, a disc renamed). Also sets `new_id` when this job assigns
    a different target spool ID than `report['spool_id']` (the ID inside the reused chunk)."""
    from dsfforza.build import port_car
    from dsfforza.build.forza_roster import Source

    out = dict(report)
    chunk_id = out.get("spool_id")
    target_id = job.get("spool_id")
    if chunk_id is not None and target_id is not None and target_id != chunk_id:
        out["new_id"] = target_id
    else:
        out.pop("new_id", None)
    entry = out.get("entry")
    if not entry:
        return out
    fresh = port_car.car_entry(
        job["media"],
        job.get("year"),
        job.get("games", ""),
        Source(**job["source"]),
        Path(job["cache"]),
        job["spool_id"],
        entry.get("host"),
        entry.get("host_name"),
        {},
        isos=[Path(p) for p in job["isos"]] if "isos" in job else None,
    )
    out["entry"] = {**entry, **{k: fresh[k] for k in ENTRY_FROM_JOB}}
    return out


def open_reuse(args, work: Path) -> tuple[object, Reuse | None]:
    """(the car store every worktree on the PC shares, the Reuse that takes cars from it and
    from the --reuse builds). The store is None with --no-store (or DSFFORZA_STORE=off), the
    Reuse None without a store and --reuse."""
    # Cars converted anywhere by the same rule are taken, not converted again.
    store = None if getattr(args, "no_store", False) else carstore.Store.default()
    reuse = Reuse(args, work, store) if getattr(args, "reuse", None) or store is not None else None
    return store, reuse


def resumed_report(job: dict, work: Path) -> dict | None:
    """--resume: the report of the car when an earlier run in this folder built it by the
    reuse rule (builder_version.why_not) from the same vanilla archive, else None."""
    old_job, old_report = work / f"{job['media']}.job.json", Path(job["report"])
    if not (old_job.exists() and old_report.exists() and Path(job["chunk"]).exists()):
        return None
    try:
        earlier = json.loads(old_job.read_text(encoding="utf-8"))
        report = json.loads(old_report.read_text(encoding="utf-8"))
    except ValueError:  # cut short by an earlier crash: build the car again
        return None
    same = builder_version.why_not(earlier, job) is None and earlier.get("dsf") == job["dsf"]
    return refresh_entry(report, job) if same and report.get("ok") else None


def clear_work(work: Path, media: str) -> None:
    """Remove everything an earlier run left in work/ for a car (its work files and
    half-written temporaries), so nothing stale is read as this run's."""
    for name in WORK_FILES + ("tmp", "json.tmp"):
        (work / f"{media}.{name}").unlink(missing_ok=True)


def take_earlier(jobs: list[dict], work: Path, *, resume: bool, reuse: Reuse | None) -> dict[str, dict]:
    """{media: report} of the cars an earlier build made: with --resume this folder's own
    (resumed_report), else what `reuse` copies from the --reuse builds and the car store.
    The other cars' leftovers in work/ are removed."""
    reused = {}
    for job in jobs:
        report = resumed_report(job, work) if resume else None
        if report is not None:
            reused[job["media"]] = report
            continue
        clear_work(work, job["media"])
        if reuse is not None:
            report = reuse.take(job)
            if report is not None:
                reused[job["media"]] = report
    return reused


def store_cars(store, reuse: Reuse | None, jobs: list[dict], work: Path, results: dict) -> None:
    """Put the cars this build converted, and those it took from elsewhere (--reuse,
    --resume), into the car store for every other build (the same car is kept once; only
    under a reusable builder version, carstore.Store.put); not the ones it took from the
    store. Then let the store evict what it doesn't keep."""
    from concurrent.futures import ThreadPoolExecutor

    current = builder_version.read()
    todo = [
        job
        for job in jobs
        if results.get(job["media"], {}).get("ok") and (reuse is None or reuse.taken_from.get(job["media"]) != STORE)
    ]
    if todo and builder_version.reusable(current):
        if len(todo) > 1:
            workers = min(8, os.cpu_count() or 4, len(todo))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(lambda j: store.put(work, j["media"], Path(j["sound_dir"]), builder=current), todo))
        else:
            job = todo[0]
            store.put(work, job["media"], Path(job["sound_dir"]), builder=current)
    store.evict()


def open_pack_reuse(args, dsf: Path, out_dir: Path, root_limit: int, reuse: Reuse | None, store):
    """The pack_reuse.PackReuse that takes what didn't change from this folder's own earlier
    pack (--resume, a rerun) and the --reuse builds' packs, or None with --no-pack-reuse."""
    if getattr(args, "no_pack_reuse", False):
        return None
    from dsfforza.build import pack_reuse

    settings = pack_reuse.settings_of(args, dsf, root_limit, gui_isos(args))
    # Cache-only builds lack disc UI textures (Textures.zip) and produce text-badge logos;
    # keep them out of the shared carstore's image/picture caches (which aren't keyed on
    # discs) so they cannot poison subsequent ISO builds, while keeping local pack reuse.
    pack_store = None if getattr(args, "cache_only", False) else store
    return pack_reuse.PackReuse(out_dir, reuse.sources if reuse is not None else [], settings, store=pack_store)
