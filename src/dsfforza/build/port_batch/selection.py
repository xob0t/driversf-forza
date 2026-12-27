"""Prepare game data and plan a batch from cached extractions or discs."""

from __future__ import annotations

from pathlib import Path

from dsfforza.build import forza_roster
from dsfforza.build.port_batch.ids import assign_ids, vanilla_ids
from dsfforza.build.port_batch.roster import Pick, gamedbs, load_roster, select
from dsfforza.build.port_batch.runtime import game_from_dsf, lower_priority, set_game_env


def _common_cache_only(
    args, cars: dict, *, explicit: bool, include_dlc: bool
) -> tuple[Path, list[Path], dict, dict[str, Path]]:
    """Finish `common()` in cache-only mode without touching any Forza disc images."""
    from dsfforza.game import game_data

    why = " (--cache-only)" if explicit else " (no Forza disc images)"
    print(f"cache-only mode{why}: {len(cars)} cars in {args.cache}")
    if not include_dlc:
        print("FM4 DLC packs: left out (--no-fm4-dlc)")
    game_data.prepare(game_from_dsf(args.dsf), [], log=lambda t: print(f"prepare: {t}"))
    dbs = gamedbs([], args.cache, cache_only=True, include_dlc=include_dlc)
    return args.dsf, [], cars, dbs


def common(args) -> tuple[Path, list[Path], dict, dict[str, Path]]:
    """What every command needs first: DSF_GAME_DIR from --dsf, the FM4 DLC packs (or
    --no-fm4-dlc), Idle priority, the disc images identified by their content (or cached
    cars when no ISOs exist or `--cache-only` is set), game_data prepare, the roster,
    the gamedbs and the string tables. Returns (dsf, isos, cars, dbs)."""
    from dsfforza.build import fm4_dlc

    set_game_env(args.dsf)
    no_dlc = bool(getattr(args, "no_fm4_dlc", False))
    explicit_cache_only = bool(getattr(args, "cache_only", False))
    if no_dlc or explicit_cache_only:
        fm4_dlc.disable()  # this process and its workers
    lower_priority()
    if explicit_cache_only:
        cars = load_roster([], args.cache, cache_only=True, include_dlc=not no_dlc)
        if not cars:
            raise SystemExit(f"no cached cars in {args.cache} (extract from Forza disc images first)")
        return _common_cache_only(args, cars, explicit=True, include_dlc=not no_dlc)
    isos = [p.resolve() for p in (args.iso or forza_roster.default_images())]
    if not isos:
        cached = load_roster([], args.cache, cache_only=True, include_dlc=not no_dlc)
        if not cached:
            raise SystemExit("no Forza disc images (assets/*.iso or --iso)")
        args.cache_only = True
        fm4_dlc.disable()
        return _common_cache_only(args, cached, explicit=False, include_dlc=not no_dlc)
    # What each image is, from its default.xex (any file names); a missing game's cars are skipped.
    discs = forza_roster.identify_all(isos)
    found, notes = forza_roster.disc_summary(discs)
    if not found:
        raise SystemExit("no Forza disc among the images: " + "; ".join(f"{d.path.name}: {d.error}" for d in discs))
    print(f"disc images: {', '.join(found)}")
    for note in notes:
        print(f"  {note}")
    packs = fm4_dlc.packages()
    if packs:
        print(f"FM4 DLC packs: {len(packs)} ({', '.join(p.name for p in packs)})")
    elif not fm4_dlc.enabled():
        print("FM4 DLC packs: left out (--no-fm4-dlc)")
    from dsfforza.game import game_data

    game_data.prepare(game_from_dsf(args.dsf), isos, log=lambda t: print(f"prepare: {t}"))
    cars = load_roster(isos)
    dbs = gamedbs(isos, args.cache)
    string_tables(isos)
    return args.dsf, isos, cars, dbs


def string_tables(isos: list[Path]) -> None:
    """Forza's string tables (car, maker and family names) into out/cache/<game>/strings
    from the given disc images, found by title: gui_assets.car_texts and car_groups read
    them there, whatever the images are called."""
    from dsfforza.build.forza_roster import game_discs
    from dsfforza.formats import forza_strings

    for game, iso in game_discs(isos).items():
        if game in ("FH1", "FM4"):
            try:
                forza_strings.Strings(game.lower(), iso=iso)
            except Exception as error:  # noqa: BLE001 - printed; names then come from the media names
                print(f"warning: {game} string tables from {iso.name}: {type(error).__name__}: {error}")


def print_plan(picks: list[Pick]) -> None:
    """The plan as a table: ID, car, game, year, body, drive, power, host and counterpart, notes."""
    print(f"{'ID':>4}  {'car':30} {'game':4} {'year':4}  {'body':11} {'drive':5} {'kW':>5}  host / counterpart")
    for p in picks:
        cp = f"   vanilla {p.counterpart} {p.counterpart_model}" if p.counterpart else ""
        guess = "?" if p.host_guess else ""
        if p.host_free and p.host:
            host = f"{p.host} {p.host_model[:26]} (host-free)"
        elif p.host:
            host = f"{p.host} {p.host_model[:26]} ({p.host_score:.0f}{guess})"
        else:
            host = "-"
        print(
            f"{p.spool_id or '':>4}  {p.media:30} {p.game:4} {p.year or '':4}  {p.body:11} {p.drive or '':5} "
            f"{p.power_kw or 0:5.0f}  {host}{cp}"
            + (f"  !! {'; '.join(p.notes)}" if p.notes else "")
            + (f"  ({p.notes_soft})" if p.notes_soft else "")
        )
    if any(p.host_guess and p.host for p in picks):
        print("(score?): car not extracted yet, its door count from the body class; the build may pick another host")


def cmd_plan(args) -> None:
    """port_batch plan: the selection with its hosts and IDs as a table (and with --tsv as a
    tab-separated file); nothing is built."""
    dsf, isos, cars, dbs = common(args)
    picks = select(args, cars, dsf, dbs)
    _, taken = vanilla_ids(dsf)
    assign_ids(picks, taken, args.id_policy, args.first_id, isos)
    picks = [p for p in picks if not p.placeholder]
    print_plan(picks)
    print(f"{len(picks)} cars")
    if args.tsv:
        cols = [
            "spool_id",
            "media",
            "game",
            "year",
            "make",
            "body",
            "drive",
            "power_kw",
            "host",
            "host_model",
            "host_score",
            "counterpart",
            "counterpart_model",
            "notes",
        ]
        rows = ["\t".join(cols)] + [
            "\t".join(str(getattr(p, c) if c != "notes" else "; ".join(p.notes)).replace("None", "") for c in cols)
            for p in picks
        ]
        args.tsv.write_text("\n".join(rows) + "\n", encoding="utf-8")
        print(f"wrote {args.tsv}")
