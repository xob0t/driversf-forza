"""Read, describe and select the Forza cars for a batch."""

from __future__ import annotations

import hashlib
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from dsfforza import REPO
from dsfforza.build import forza_roster, gentle


@dataclass
class Pick:
    """One car of a selection, as plan prints it and build converts it: the car and its
    Forza source, body, drive and power, the best host and the vanilla counterpart, the
    spool ID assign_ids gives it, and notes (a car with notes isn't built). A placeholder
    holds the ID of a --fm4-dlc-cars car whose pack isn't there, and is listed nowhere."""

    media: str
    game: str
    year: int | None
    games: str
    source: dict
    make: str = ""
    body: str = ""
    drive: str | None = None
    power_kw: float | None = None
    host: int | None = None
    host_model: str = ""
    host_score: float = 0.0
    counterpart: int | None = None  # vanilla car of the same model (identity 60)
    counterpart_model: str = ""
    spool_id: int | None = None
    host_guess: bool = False  # car not extracted yet: doors from the body class, the build may pick another host
    notes: list[str] = field(default_factory=list)
    notes_soft: str = ""  # informational (e.g. why no garage ID)
    placeholder: bool = False
    host_free: bool = False


def _without_dlc(cars: dict) -> dict:
    """Copy of `cars` with DLC sources removed (for `--no-fm4-dlc` in cache-only mode)."""
    out = {}
    for k, car in cars.items():
        kept = [s for s in car.sources if not s.dlc]
        if kept:
            out[k] = forza_roster.Car(car.name, kept, car.year)
    return out


def load_roster(
    isos: list[Path],
    cache: Path | None = None,
    *,
    cache_only: bool = False,
    include_dlc: bool = True,
):
    """The cars of the disc images and of the FM4 DLC packs under assets/ (fm4_dlc.packages:
    none with --no-fm4-dlc), or of already-extracted `cache` when `cache_only` or `isos` is empty."""
    if not cache_only and isos:
        from dsfforza.build import fm4_dlc
        from dsfforza.build.forza_roster import roster

        cars, _ = roster(isos, fm4_dlc.packages())
        return {k: c for k, c in cars.items() if c.kind == "car"}
    cars = forza_roster.scan_cache(cache if cache is not None else REPO / "out" / "cache")
    if not include_dlc:
        cars = _without_dlc(cars)
    return {k: c for k, c in cars.items() if c.kind == "car"}


DLC_LIST = REPO / "tools" / "batches" / "fm4-dlc.txt"  # the DLC cars no disc has, by pack


def dlc_requests(cars: dict, path: Path = DLC_LIST) -> list[tuple[str, str | None]]:
    """--fm4-dlc-cars: the cars of `path` (tools/batches/fm4-dlc.txt) that the roster has from
    a DLC pack found, in the list's order (a pack the user lacks adds nothing)."""
    out = []
    for media, game in read_list(path):
        car = cars.get(media.lower())
        if car is not None and any(s.dlc and s.kind == "car" for s in car.sources):
            out.append((car.name, game))
    return out


def dlc_slots(picks: list[Pick], path: Path = DLC_LIST) -> list[Pick]:
    """`picks` (those of dlc_requests, in its order) with a placeholder for each other car of
    `path`, in the list's order, so a DLC car's ID doesn't depend on which packs are there
    (assign_ids): adding a pack leaves the other DLC cars' IDs, and so their converted
    copies, as they were."""
    by_media = {p.media.lower(): p for p in picks}
    out = []
    for media, game in read_list(path):
        pick = by_media.pop(media.lower(), None)
        note = "its FM4 DLC pack isn't there"
        out.append(pick or Pick(media, game or "FM4", None, "", {}, notes=[note], placeholder=True))
    return out + list(by_media.values())


def gamedbs(
    isos: list[Path],
    cache: Path,
    *,
    cache_only: bool = False,
    include_dlc: bool = True,
) -> dict[str, Path]:
    """{game: gamedb} for the plan's lookups by media name: FM4's with the DLC packs' rows when
    they are used (fm4_dlc.gamedb; it holds every disc row as it is)."""
    out = {}
    if not cache_only and isos:
        from dsfforza.build import fm4_dlc

        for game in ("FH1", "FM4"):
            db = fm4_dlc.gamedb(isos, game, cache)
            if db:
                out[game] = db
        return out
    for game in ("FH1", "FM4"):
        db = forza_roster.cached_gamedb(game, cache, dlc=(include_dlc and game == "FM4"))
        if db:
            out[game] = db
    return out


def describe_cars(
    cars: dict,
    requests: list[tuple[str, str | None]],
    dsf: Path,
    dbs: dict[str, Path],
    cache: Path | None = None,
    *,
    host_free: bool = False,
    template_host: int | None = None,
) -> list[Pick]:
    """A Pick per (media, game or None) with body class, host and the vanilla counterpart;
    unknown names become picks with a note. In host-free mode (`host_free=True`), pins every
    car to `template_host` (default `port_car.HOST_FREE_TEMPLATE_ID`) without per-car door
    counts or ranking; otherwise picks the host as `port_car.pick_hosts` picks it."""
    from dsfforza.build import host_select as hs

    hosts = hs.survey(dsf)
    if host_free:
        return _describe(cars, requests, dbs, cache, hosts, None, host_free=True, template_host=template_host)
    memo = hs.door_memo()
    try:
        _fill_doors(cars, requests, dbs, cache, memo)
        return _describe(cars, requests, dbs, cache, hosts, memo)
    finally:
        memo.save()


DOOR_FILL_MIN = 16  # door counts to measure before they are worth a process pool


def _fill_doors(cars: dict, requests, dbs: dict[str, Path], cache: Path | None, memo) -> None:
    """Measure the door counts _describe will ask the memo for and it doesn't hold (a
    full roster's take minutes one after the other: after any change to the carbin
    reader or the door rule) in a process pool first (builder_version.Memo.fill), so the
    loop finds them. The keys and bodies are forza_info's."""
    from dsfforza.build import host_select as hs
    from dsfforza.build.port_car import CarRequest, car_folder, pick_source

    if cache is None or len(requests) < DOOR_FILL_MIN:
        return
    tasks = []
    for media, game in requests:
        car = cars.get(media.lower())
        if car is None:
            continue
        try:
            rcar, source = pick_source(cars, CarRequest(car.name, game))
        except SystemExit:
            continue
        folder = car_folder(cache, source.game, rcar.name)
        if not folder.is_dir():
            continue
        db = dbs.get(source.game)
        body = hs.forza_info(rcar.name, {source.game: db} if db else None, source.game).body
        if body in hs.DOOR_RULE_BODIES:
            key = hs.door_key(folder, rcar.name, body)
            tasks.append((key, "dsfforza.build.host_select:_carbin_doors", (folder, rcar.name, body)))
    tasks = [t for t in {t[0]: t for t in tasks}.values() if not memo.valid(t[0])]
    if len(tasks) >= DOOR_FILL_MIN:
        print(f"measuring {len(tasks)} cars' door counts (their carbins or the door code changed)")
        memo.fill(tasks, gentle.jobs(os.cpu_count() or 2))


def _describe(
    cars: dict,
    requests,
    dbs: dict[str, Path],
    cache: Path | None,
    hosts: list,
    memo,
    *,
    host_free: bool = False,
    template_host: int | None = None,
) -> list[Pick]:
    from dsfforza.build import host_select as hs
    from dsfforza.build.port_car import HOST_FREE_TEMPLATE_ID, CarRequest, car_folder, pick_source

    tid = template_host if isinstance(template_host, int) else HOST_FREE_TEMPLATE_ID
    template_rec = next((h for h in hosts if h["id"] == tid), None) if host_free else None
    template_model = template_rec["model"] if template_rec is not None else str(tid)

    picks = []
    for media, game in requests:
        car = cars.get(media.lower())
        if car is None:
            picks.append(Pick(media, game or "?", None, "", {}, notes=["not a car on the discs or DLC packs found"]))
            continue
        try:
            rcar, source = pick_source(cars, CarRequest(car.name, game))
        except SystemExit as error:
            picks.append(Pick(car.name, game or "?", car.year, car.games, {}, notes=[str(error)]))
            continue
        folder = car_folder(cache, source.game, rcar.name) if cache is not None else None
        extracted = folder is not None and folder.is_dir()
        db = dbs.get(source.game)
        info = hs.forza_info(
            rcar.name,
            {source.game: db} if db else None,
            source.game,
            None if host_free else (folder if extracted else None),
            None if host_free else memo,
        )
        counterpart = None
        for h in hosts:
            score, _ = hs.identity_score(h, info)
            if score >= 60 and not h["problems"]:
                counterpart = h
                break
        if host_free:
            picks.append(
                Pick(
                    rcar.name,
                    source.game,
                    rcar.year,
                    rcar.games,
                    asdict(source),
                    make=info.make,
                    body=info.body,
                    drive=info.drive,
                    power_kw=info.engine.power_kw,
                    host=tid,
                    host_model=template_model,
                    host_score=0.0,
                    counterpart=counterpart["id"] if counterpart else None,
                    counterpart_model=counterpart["model"] if counterpart else "",
                    host_guess=False,
                    notes=[],
                    host_free=True,
                )
            )
            continue
        ranking = hs.rank(info, hosts)
        best = ranking[0]
        picks.append(
            Pick(
                rcar.name,
                source.game,
                rcar.year,
                rcar.games,
                asdict(source),
                make=info.make,
                body=info.body,
                drive=info.drive,
                power_kw=info.engine.power_kw,
                host=None if best.excluded else best.id,
                host_model=best.host["model"],
                host_score=best.score,
                counterpart=counterpart["id"] if counterpart else None,
                counterpart_model=counterpart["model"] if counterpart else "",
                host_guess=not extracted and info.body in hs.DOOR_RULE_BODIES,
                notes=[] if not best.excluded else [f"no usable host ({best.excluded})"],
            )
        )
    return picks


def read_list(path: Path) -> list[tuple[str, str | None]]:
    """The (media, game or None) lines of a car list file: one car per line, MEDIA or
    MEDIA@fh1/@fm4, # starts a comment."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            media, _, game = line.split()[0].partition("@")
            out.append((media, game.upper() or None))
    return out


def select(args, cars: dict, dsf: Path, dbs: dict[str, Path]) -> list[Pick]:
    """The cars a plan/build selection names, described (describe_cars): the
    named ones in their order, else the roster cars the filters keep; then --exclude,
    --diverse and --max, each car once."""
    requests, named = selection_requests(args, cars)
    dlc_start = len(requests)
    if getattr(args, "fm4_dlc_cars", False):
        requests.extend(dlc_requests(cars))
    if named and not requests:
        raise SystemExit("no cars in the requested lists or available FM4 DLC packs")
    picks = describe_cars(
        cars,
        requests,
        dsf,
        dbs,
        args.cache,
        host_free=bool(getattr(args, "host_free", False)),
        template_host=getattr(args, "_plan_host", None),
    )
    if len(requests) > dlc_start:
        picks[dlc_start:] = dlc_slots(picks[dlc_start:])
    excluded = {e.lower() for e in args.exclude or []}
    keep = (lambda _: True) if named else roster_filter(args)  # a named list is taken as given
    out = [p for p in picks if p.media.lower() not in excluded and keep(p)]
    if args.diverse:
        out = diverse(out, args.diverse)
    if args.max:
        out = out[: args.max]
    return unique_cars(out)


def selection_requests(args, cars: dict) -> tuple[list[tuple[str, str | None]], bool]:
    """(the (media, game or None) requests of a selection, whether they were named): --car,
    --list, else every roster car (of --game) by name. select appends DLC separately
    so it knows which picks need placeholders for missing packs."""
    named = [(m, g.upper() or None) for m, _, g in (c.partition("@") for c in args.car or [])]
    for path in args.list or []:
        named += read_list(path)
    if args.car or args.list or getattr(args, "fm4_dlc_cars", False):
        return named, True
    game = args.game.upper() if args.game else None
    roster_cars = sorted(cars.values(), key=lambda c: c.name.lower())
    return [(c.name, game) for c in roster_cars if not game or game in c.games.split(",")], False


def roster_filter(args):
    """A predicate over Picks for a roster selection's filters: no notes, --game, --make (a
    make code or name), --body (race cars only when named), --year, --counterpart and
    --no-counterpart."""
    game = args.game.upper() if args.game else None
    makes = {m.strip().lower() for m in (args.make or "").split(",") if m.strip()}
    bodies = {b.strip().lower() for b in (args.body or "").split(",") if b.strip()}
    years = None
    if args.year:
        lo, _, hi = args.year.partition("-")
        years = (int(lo or 0), int(hi or 9999))

    def keep(p: Pick) -> bool:
        if p.notes or (game and p.game != game):
            return False
        if makes and p.make.lower() not in makes and p.media.split("_")[0].lower() not in makes:
            return False
        if (bodies and p.body not in bodies) or (not bodies and p.body == "race"):
            return False
        if years and not (p.year and years[0] <= p.year <= years[1]):
            return False
        if args.no_counterpart and p.counterpart is not None:
            return False
        return not (args.counterpart and p.counterpart is None)

    return keep


def unique_cars(picks: list[Pick]) -> list[Pick]:
    """The picks without repeats of a car (by media name, case-blind), first one kept."""
    seen = set()
    out = []
    for p in picks:
        if p.media.lower() not in seen:
            seen.add(p.media.lower())
            out.append(p)
    return out


def diverse(picks: list[Pick], count: int) -> list[Pick]:
    """Round-robin over body classes, each class ordered by a stable hash, so the
    pick spreads over classes, makes and eras without being random per run."""
    groups: dict[str, list[Pick]] = {}
    for p in sorted(picks, key=lambda p: hashlib.sha1(p.media.encode()).hexdigest()):
        groups.setdefault(p.body, []).append(p)
    out, makes = [], set()
    while len(out) < count and any(groups.values()):
        for body in sorted(groups):
            if groups[body] and len(out) < count:
                # prefer a make not taken yet
                bucket = groups[body]
                index = next((i for i, p in enumerate(bucket) if p.make not in makes), 0)
                p = bucket.pop(index)
                makes.add(p.make)
                out.append(p)
    return out
