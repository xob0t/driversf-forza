"""Resolve FH4 and disc selections before a desktop build, then publish one package set."""

import json
from dataclasses import dataclass
from pathlib import Path

from dsfforza.build import fh4, install_ops, jobpool, port_batch
from dsfforza.formats import fh4_db


@dataclass
class Selection:
    cars: Path
    database: Path
    names: list[str]
    # None uses the installer's normal default list and DLC policy.
    disc_names: list[str] | None
    discover: bool


def select(args) -> Selection:
    """Unqualified requests prefer FH4. Only explicitly supplied ISOs join a PC build."""
    if not args.fh4 or not args.fh4_db:
        raise ValueError("Supply --fh4 GAME_ROOT and --fh4-db SQLITE together")
    cars = args.fh4 / "media" / "cars"
    archives = {p.stem.casefold(): p.stem for p in cars.glob("*.zip") if p.stem.casefold() != "shared"}
    if not archives:
        raise ValueError(f"No FH4 car archives in {cars}")
    with fh4_db.connect(args.fh4_db) as db:
        if not fh4_db.has_powertrain(db):
            raise ValueError("--fh4-db requires a full FH4 SQLite export")
    if not args.car and not args.list:
        fh4.check_shared_inputs(cars)
        return Selection(cars, args.fh4_db, sorted(archives.values()), None if args.iso else [], True)
    requests = [(m, g.upper() or None) for m, _, g in (name.partition("@") for name in args.car or [])]
    for path in args.list or []:
        requests.extend(port_batch.read_list(path))
    if not requests:
        raise ValueError("No cars in the supplied lists")
    pc, disc = [], []
    seen = {}
    for media, game in requests:
        key = media.casefold()
        if game not in (None, "FH4", "FH1", "FM4"):
            raise ValueError(f"Unknown Forza source for {media}: {game}")
        source = "FH4" if game == "FH4" or (not game and key in archives) else game
        if key in seen:
            if seen[key] != source:
                raise ValueError(f"Conflicting sources for {media}")
            continue
        seen[key] = source
        if source == "FH4":
            if key not in archives:
                raise ValueError(f"No FH4 archive for {media}")
            pc.append(archives[key])
        elif args.iso:
            disc.append(f"{media}@{game}" if game else media)
        else:
            raise ValueError(f"{media} needs a disc source. Supply --iso or choose an installed FH4 car")
    if pc:
        fh4.check_shared_inputs(cars)
    return Selection(cars, args.fh4_db, pc, disc, False)


def build(selection, out, args, reporter):
    """Keep FH4 diagnostics separate from port_batch work files and reuse records."""
    rows = [{"media": name} for name in selection.names]
    with jobpool.acquire("FH4 stock"):
        specs = fh4.stock(selection.cars, selection.database, rows, out / "stock", players_only=True)
    if not selection.discover and len(specs) != len(rows):
        skipped = set(selection.names) - {s.media for s in specs}
        raise ValueError(f"Not FH4 player cars: {', '.join(sorted(skipped))}")
    reporter.note(f"Building {len(specs)} FH4 cars from {selection.cars}")

    def progress(done, total, media, failure):
        reporter.note(f"FH4 {done}/{total} {media}: {failure or 'OK'}")

    fh4.fleet(
        selection.cars,
        out,
        specs,
        args.jobs,
        selection.database,
        prepared=True,
        compression=args.car_compression,
        progress=progress,
    )
    return [s.media for s in specs]


def publish(staging, *, mixed):
    """Move validated PC packages within staging before the installer promotes the directory."""
    pc = staging / "fh4"
    files, manifest = install_ops.check_build_packages(pc)
    report = staging / "batch-report.json"
    batch = {}
    if mixed:
        _, base = install_ops.check_build_packages(staging)
        if base.get("vanilla_sha256", base.get("stock_sha256")) != manifest["vanilla_sha256"]:
            raise ValueError("Disc and FH4 builds used different vehicle archives")
        rows = fh4.preferred(base["cars"], manifest["cars"])
        if len(rows) != len(base["cars"]) + len(manifest["cars"]):
            raise ValueError("Disc selection still contains a car from the FH4 build")
        # The disc archive and probe IDs describe only the disc subset.
        # Preserve the fields read by the install report for the combined build.
        for field in ("created", "batch"):
            if field in base:
                manifest[field] = base[field]
        batch = json.loads(report.read_text(encoding="utf-8"))
    else:
        rows = manifest["cars"]
    packages = staging / "packages"
    packages.mkdir(exist_ok=True)
    for path in files:
        path.rename(packages / path.name)
    batch.setdefault("ok", []).extend(manifest["cars"])
    # Disc reuse counts exclude the freshly linted and rendered PC cars.
    if stats := batch.get("timings_s", {}).get("pack_reuse_stats"):
        stats["whole"] = None
        for field in ("linted", "pictures_made"):
            stats[field] = (stats.get(field) or 0) + len(files)
    report.write_text(json.dumps(batch, indent=2), encoding="utf-8")
    (staging / "dngvehicles.json").write_text(json.dumps({**manifest, "cars": rows}, indent=2), encoding="utf-8")
    (pc / "dngvehicles.json").unlink()
    (pc / "packages").rmdir()
    install_ops.check_build_packages(staging)
