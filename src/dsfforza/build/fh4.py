"""Discover local FH4 player cars and build standalone or mixed DSF package rosters."""

import argparse
import contextlib
import gc
import hashlib
import io
import json
import math
import os
import re
import shutil
import sqlite3
import struct
import sys
import zipfile
import zlib
from dataclasses import asdict, dataclass
from functools import cached_property, lru_cache
from pathlib import Path

from PIL import Image

from dsfforza.build import (
    car_compression,
    car_package,
    dsfcar,
    gentle,
    handling,
    host_select,
    jobpool,
    port_batch,
    port_car,
)
from dsfforza.build.port_batch.runtime import WORKER_ENV
from dsfforza.convert import fh4 as scene_data
from dsfforza.convert import fh4_sound, lights
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.fh4 import SIZE, member, palette, read_car, reader, scene_file
from dsfforza.formats import fh4_db
from dsfforza.formats.chnk import read_chunk, read_root, write_chunk
from dsfforza.game import fh4_badges, game_paths
from dsfforza.game import gui_assets as gui

SPOOL = 1  # single new model in the standalone merged archive
# Measured on ocean across 8 FH4 cars with _release_car() + glibc malloc_trim(0):
# post-release RSS stayed <= 951 MiB (VmHWM 1540 MiB at car 6, 1759 MiB at car 8).
FLEET_MAX_TASKS_PER_CHILD = 8


def _limit_blas_threads() -> None:
    """Pin BLAS/OpenMP pools to one thread (matching port_batch.runtime.WORKER_ENV)
    so multi-core hosts do not spin-wait inside OpenBLAS."""
    for key, value in WORKER_ENV.items():
        os.environ.setdefault(key, value)
    gui.one_blas_thread()


@dataclass(frozen=True)
class Spec(scene_data.Spec):
    host_free: bool = False


def _stock_inputs(database, spec):
    """Check the manifest before using stock tracks, even on exports without engine tables."""
    if database is None:
        return None, None
    with fh4_db.connect(database) as db:
        row = fh4_db.car_row(db, spec.media, spec.ordinal)
        year, front, rear, _ = fh4_db.dimensions(db, row)
        if (spec.year, tuple(spec.tyre), tuple(spec.rear_tyre or spec.tyre)) != (year, front, rear):
            raise ValueError(
                f"{spec.media}: year or wheel sizes disagree with the FH4 database. Refresh with fh4 stock"
            )
        layout = fh4_db.axle_layout(db, spec.ordinal)
        physics = handling._read_car(db, row, database) if fh4_db.has_powertrain(db) else None
        return physics, layout


def powertrain(database, spec):
    """Only a full FH4 export can supply engine, drive and motor records."""
    return _stock_inputs(database, spec)[0]


def _port_car_args(dsf: Path, dest: Path, spec, *, physics, host_free: bool | None = None) -> object:
    """Build `port_car` args for FH4 (`host_free` defaults to `spec.host_free`)."""
    use_host_free = bool(getattr(spec, "host_free", False)) if host_free is None else bool(host_free)
    args = port_car.build_parser().parse_args(
        [
            "--dsf",
            str(dsf),
            "--out",
            str(dest),
            "--car",
            spec.media,
            "--host",
            str(spec.host),
            *(["--host-free"] if use_host_free else ["--legacy-host"]),
            "--vehicle-buffer",
            *([] if physics else ["--no-handling", "--no-forza-sound"]),
            "--damage",
            "hull",
            "--glass-links",
            # FH4 exterior LOD0 already includes its own outward-facing cabin.
            "--no-chase-cabin",
        ]
    )
    if physics:
        args.handling = "fh4"
    return args


def _write_lua(out: Path, spec, report: dict) -> None:
    car_entry = {
        "host": spec.host,
        "spool_id": SPOOL,
        "media": spec.media,
        "name": spec.display,
        "make": spec.make,
        "model": spec.model,
        "year": spec.year,
        "game": "FH4",
        "handling": report.get("handling"),
        **({"vehicle_stats": report["vehicle_stats"]} if report.get("vehicle_stats") else {}),
    }
    (out / "dngvehicles.lua").write_text(
        port_car.lua_snippet({"archive": "dngvehicles.sp", "cars": [car_entry]}),
        encoding="utf-8",
    )


def _host_free_info(spec, database, car, dims):
    info = host_select.forza_info(
        spec.media, {"FH4": database} if database else {}, "FH4", car=car if dims is not None else None, dims=dims
    )
    if info.year is None:
        info.year = spec.year
    return info


class _PackageInputs:
    """One fleet worker's read-only inputs. Load each inside its normal jobpool scope."""

    def __init__(self, cars):
        self.cars = cars
        self.root = None

    @cached_property
    def backdrop(self):
        backdrop, _ = gui.vanilla_backdrop_with_coverage(jobs=1, cache_dir=gui.CACHE, fill_unknown=True)
        return backdrop

    @cached_property
    def game_emblem(self):
        return emblem(self.cars)

    def vanilla(self, stream, args):
        # read_root checks path, size and mtime. All FH4 jobs use --vehicle-buffer
        # and the default MDXN limit, independent of the donor or host-free mode.
        root = read_root(stream)
        if self.root is not root:
            self.limits = port_car.build_limits(stream, root.entries, args)
            self.root = root
        return root, self.limits


@lru_cache(maxsize=1)
def _package_inputs(cars):
    return _PackageInputs(cars)


def _lint_chunk(out, chunk, dsf, spec, report):
    # As in port_batch, register on a fresh shallow view. register_clones also
    # edits nested SSIC entries, so a copy of the cached root list isn't enough.
    car = {
        "media": spec.media,
        "host": spec.host,
        "chunk": str(chunk),
        "chunk_id": SPOOL,
        "spool_id": SPOOL,
        "vsct": report.get("vsct"),
    }
    plan = port_batch.write_plan(out / "lint.json", dsf, [car])
    car["cockpit"] = report.get("cockpit")  # plain_glass uses the conversion report
    try:
        port_batch._lint_in_process(plan, dsf, [car], print)
    finally:
        plan.unlink()
    if car["lint"] != "ok":
        print(car["lint"])
        raise ValueError("Archive lint failed")
    print("0 problem(s)")


def _write_archive(stream, entries, clones, spec, report, dest, dsf):
    vsct = port_car.vsct_spec_from_dict(report.get("vsct"))
    port_car.clone_vehicle.register_clones(stream, entries, clones, spec.host, SPOOL, vsct=vsct)
    memo = {}
    version = port_car.vehicle_spool.output_version(entries, memo, merged=True)
    with dest.open("wb") as handle:
        write_chunk(handle, stream, entries, version, memo)
    ok, text = port_car.run_lint(dest, SPOOL, dsf, spec.host, plain_glass=port_batch.plain_glass(report))
    print(text)
    if not ok:
        raise ValueError("Archive lint failed")


def missing_lamp_functions(lamps):
    functions = {lamp["function"] for lamp in lamps}
    if functions & {lights.DRL_IND, lights.BRAKE_IND}:
        functions.add(lights.INDICATOR)
    return sorted({lights.HEAD, lights.TAIL, lights.INDICATOR, lights.REVERSE} - functions)


def run(cars, out, spec, database=None, *, previews=True, merged_archive: bool = True):
    out.mkdir(parents=True, exist_ok=False)
    work = out / "work"
    work.mkdir()
    folder = out / spec.media
    folder.mkdir()
    physics, layout = _stock_inputs(database, spec)
    car, dims, sheets, tracks = read_car(cars, folder, spec, layout=layout, database=database)
    colours, dials = car.scene.colours, car.scene.gauges
    print(dims, colours)
    print({s.name: sum(len(m.indices) // 3 for m in s.subsections if m.lod == 1) for s in car.sections})
    dsf = game_paths.vanilla(None)
    dest = out / "dngvehicles.sp"
    effective_host_free = bool(getattr(spec, "host_free", False)) and getattr(dims, "middle_axle", None) is None
    args = _port_car_args(dsf, dest, spec, physics=physics, host_free=effective_host_free)
    if physics:
        args.forza_sound_dir = out / "sound" if previews else None
    chunk = work / (spec.media + ".chnk")
    with dsf.open("rb") as stream:
        if merged_archive:
            root = read_chunk(stream, 0)
            limits = port_car.build_limits(stream, root.entries, args)
        else:
            root, limits = _package_inputs(cars).vanilla(stream, args)
        entries = root.entries.copy()
        info = _host_free_info(spec, database, car, dims) if effective_host_free else None
        plan, reason = (
            fh4_sound.plan(stream, entries, dsf, cars, database, spec.media, physics.redline)
            if physics
            else (None, None)
        )
        with fm.scene_atlas(folder, SIZE, SIZE, sheets.raw):
            clones, report = port_car.build_car(
                stream,
                entries,
                spec.host,
                SPOOL,
                car,
                dims,
                args,
                *limits,
                print,
                gamedb=database if physics else None,
                forza_sound=plan,
                forza_sound_report=reason,
                game="FH4",
                info=info,
            )
        if sheets.private_gauge is not None:
            from dsfforza.build import fh4_dial_art

            clones = fh4_dial_art.install(
                stream, clones, report, sheets.private_gauge, folder, limits, port_car.read_capacity(args)
            )
        report["fh4"] = {
            "specification": asdict(spec),
            "axle_layout": asdict(layout) if layout is not None else None,
            "powertrain_db": database.name if physics else None,
            "unresolved_swatches": sorted(sheets.unresolved),
            "dial_calibrations": {k: asdict(cal) for k, (_, cal) in dials.items()},
            "dial_sweeps": {k: g.sweep_deg for k, (g, _) in dials.items()},
            "lamp_hinges": {k: p for k, (p, _) in tracks.items()},
        }
        lamps = report.get("lights", {}).get("lamps", [])
        missing = missing_lamp_functions(lamps)
        report["fh4"]["missing_lamp_functions"] = missing
        (out / "report.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        if missing:
            print("Incomplete FH4 lamp mapping:", ", ".join(missing))
        expected_handling = "dsf-synth" if effective_host_free else "dsf"
        if physics and report.get("handling", {}).get("source") != expected_handling:
            raise ValueError(f"{spec.media}: could not apply FH4 handling. See report.json")
        if not lamps or not report.get("cockpit", {}).get("interior"):
            raise ValueError("No mapped lamps or driver interior. See report.json")
        if tracks and sum(
            1 for g in report["damage"].get("independent_panels", {}).get("groups", ()) if g["owner_role"] == 37
        ) != len(tracks):
            raise ValueError("Missing independent headlamp panels")
        if colours and not report.get("paint", {}).get("installed"):
            raise ValueError("No manufacturer palette installed")
        with chunk.open("wb") as handle:
            write_chunk(handle, stream, clones, root.version)
        if merged_archive:
            _write_archive(stream, entries, clones, spec, report, dest, dsf)
            _write_lua(out, spec, report)
        else:
            _lint_chunk(out, chunk, dsf, spec, report)
    return chunk, dsf, report.get("handling", {}).get("bars", {})


def template():
    with gui.vanilla_file("Install/gui.sp").open("rb") as stream:
        return gui.find_picture(stream, read_chunk(stream, 0, depth=0), "nissan_370z")


@contextlib.contextmanager
def _emblem_source(cars):
    folder = cars.parent / "ui/textures"
    for path in (folder / "hires/data_bound/Anthem.zip", folder / "data_bound/Anthem.zip"):
        if path.is_file():
            with zipfile.ZipFile(path) as z:
                name = member(z, "Icons/Anthem-Logo-Vert.swatchbin")
                yield z, name
                return
    raise FileNotFoundError("FH4 ui/textures/data_bound/Anthem.zip is required for the garage emblem")


def check_shared_inputs(cars):
    """Fail before fleet discovery if the reader, localized names or title mark are missing."""
    reader()
    try:
        _strings(cars)
        with _emblem_source(cars) as (archive, name):
            archive.read(name)
    except (KeyError, zipfile.BadZipFile) as exc:
        raise ValueError(f"Invalid FH4 string table or emblem archive: {exc}") from exc


def emblem(cars):
    """Decode the vertical FH4 title mark from the game's UI archive, independent of the marque."""
    with _emblem_source(cars) as (archive, name):
        ns = reader()
        ns["open"] = lambda key, *_args: io.BytesIO(archive.read(key))
        texture = ns["Texture"](name)
        texture.deserialize()
    image = Image.open(io.BytesIO(texture.buffer)).convert("RGBA")
    logo = gui.Image(*image.size, image.tobytes())
    return gui.picture_dds(gui.forza_emblem_tile(logo), template())


def _identity(row):
    """Canonical (make, year, model) identity when a row carries all three fields, else None."""
    make, year, model = row.get("make"), row.get("year"), row.get("model")
    if (
        not isinstance(make, str)
        or not isinstance(model, str)
        or type(year) is not int
        or not make.strip()
        or not model.strip()
    ):
        return None
    norm_model = " ".join(model.split()).casefold()
    norm_make = gui.dsf_make(" ".join(make.split()), norm_model).casefold()
    return (norm_make, year, norm_model)


def _package_names(path: Path) -> dict:
    """Read (make, year, model) from a .dsfcar manifest when present; empty dict for stubs."""
    try:
        with zipfile.ZipFile(path) as zf:
            raw = json.loads(zf.read(dsfcar.MANIFEST).decode("utf-8"))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, zlib.error):
        return {}
    names = raw.get("names") if isinstance(raw, dict) else None
    if not isinstance(names, dict):
        return {}
    return {k: names[k] for k in ("make", "year", "model") if names.get(k) is not None}


def preferred(base, additions):
    """Keep unrelated package keys. Replace every same-media or exact (make, year, model)
    edition with the supplied FH4 entries."""
    media = set()
    identities = set()
    for row in additions:
        name = row["media"].casefold()
        if row["game"] != "FH4" or name in media:
            raise ValueError(f"Expected one FH4 package per media name: {name}")
        media.add(name)
        if (ident := _identity(row)) is not None:
            identities.add(ident)
    return [
        row
        for row in base
        if row["media"].casefold() not in media and ((ident := _identity(row)) is None or ident not in identities)
    ] + additions


def roster_plan(rows, old_ids, available):
    """Keep FH4 first, then older packages in build order. Reuse identity before recycling a slot."""

    def key(row):
        return dsfcar.key_of(row["game"], row["media"])

    ordered = sorted(rows, key=lambda row: row["game"] != "FH4")
    if sum(row["game"] == "FH4" for row in ordered) > len(available):
        raise ValueError("FH4 alone exceeds the available slots")
    if len({r["media"].casefold() for r in ordered}) != len(ordered):
        raise ValueError("Duplicate media in roster")
    choose = ordered[: len(available)]
    free = set(available)
    ids = {}
    for row in choose:
        wanted = old_ids.get(key(row))
        if wanted in free:
            ids[key(row)] = wanted
            free.remove(wanted)
    for row in choose:
        if key(row) in ids:
            continue
        # Inactive editions can already have their own reservations.
        for game in ("FH4", "FH1", "FM4"):
            prior = dsfcar.key_of(game, row["media"]).casefold()
            candidates = [i for k, i in old_ids.items() if k.casefold() == prior and i in free]
            if candidates:
                ids[key(row)] = candidates[0]
                free.remove(candidates[0])
                break
    previously_used = set(old_ids.values())
    slots = iter(sorted((i for i in available if i in free), key=lambda i: i in previously_used))
    for row in choose:
        if key(row) not in ids:
            ids[key(row)] = next(slots)
    return choose, ids, ordered[len(choose) :]


def stage(base, packages, out, *, roster_state=None):
    """Prepare an install-only roster. Never write to the input build or the game."""
    from dsfforza.build import install_ops

    if not packages:
        raise ValueError("No FH4 packages supplied")
    files, manifest = install_ops.check_build_packages(base)
    sources = {path.stem: path for path in files}
    additions = []
    title_marks = set()
    for path in packages:
        data, _, images = dsfcar.read(path)
        source = data["source"]
        if "hud.multi_emblem" not in data["requires"]:
            raise ValueError(f"Rebuild {path.name} with FH4 emblem support")
        title_marks.add(images.get(dsfcar.EMBLEM))
        if len(title_marks) > 1:
            raise ValueError("FH4 packages use inconsistent game emblems")
        if data["key"] != dsfcar.key_of("FH4", source["media"]) or dsfcar.EMBLEM not in images:
            raise ValueError(f"Expected an FH4 car with game emblem: {path}")
        names = data["names"]
        additions.append(
            {
                "game": source["game"],
                "media": source["media"],
                "name": names["display"],
                "make": names["make"],
                "year": names.get("year"),
                "model": names["model"],
            }
        )
        sources[data["key"]] = path
    base_rows = [
        {**row, **_package_names(sources[dsfcar.key_of(row["game"], row["media"])])} for row in manifest["cars"]
    ]
    selected = preferred(base_rows, additions)
    if roster_state:
        from dsfforza.build import car_manager

        old_ids = json.loads(roster_state.read_text(encoding="utf-8"))["ids"]
        blocked = car_manager.reserved_ids() | car_manager.archive_ids(game_paths.vanilla(None))
        available = [i for i in car_manager.id_order() if i not in blocked]
        selected, ids, omitted = roster_plan(selected, old_ids, available)
    out.mkdir(parents=True, exist_ok=False)
    if roster_state:
        (out / "roster-ids.json").write_text(json.dumps(ids, indent=2), encoding="utf-8")
        (out / "omitted.json").write_text(json.dumps([row["media"] for row in omitted], indent=2), encoding="utf-8")
        print(f"{len(omitted)} older cars left out for capacity. Review roster-ids.json before replacing reservations.")
    dest = out / "packages"
    dest.mkdir()
    rows = []
    for row in selected:
        key = dsfcar.key_of(row["game"], row["media"])
        shutil.copyfile(sources[key], dest / (key + dsfcar.SUFFIX))
        rows.append({"game": row["game"], "media": row["media"]})
    info = {"cars": rows, "vanilla_sha256": manifest.get("vanilla_sha256") or manifest.get("stock_sha256")}
    (out / "dngvehicles.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    install_ops.check_build_packages(out)
    print(f"{len(rows)} packages staged in {out}, including {len(additions)} supplied FH4 cars")


def images(out, backdrop, spec, game_emblem, *, fonts=None, logo=None, archive=None):
    from dsfforza.game import plate_fonts

    badge = gui.badge_glyph(logo or gui.maker_badge(gui.dsf_make(spec.make, spec.model)))
    images = {dsfcar.BADGE: dsfcar._png_bytes(badge)}
    images[dsfcar.EMBLEM] = game_emblem
    plate = gui.nameplate(spec.model, face=plate_fonts.fh4_face(fonts) if fonts else None)
    plate.kind = "plate"  # Match the HUD cell offset in the garage, including offline fallback.
    scene = gui.render_car(archive or out / "dngvehicles.sp", SPOOL)
    images[dsfcar.PICTURE] = gui.finish_picture(scene, badge, plate, backdrop, template(), out / "garage.png")
    images[dsfcar.PLATE] = dsfcar._png_bytes(plate)
    return images


def package(
    chunk,
    dsf,
    out,
    backdrop,
    spec,
    game_emblem,
    bars,
    *,
    compression=car_compression.DEFAULT,
    vsct=None,
    vehicle_stats=None,
    fonts=None,
    logo=None,
    merged_archive=False,
):
    model_id, raw = car_package.make_bytes(chunk, None, spec.host, dsf, vsct_override=vsct)
    # build_package() already holds an outer jobpool slot; nested parallel compression would
    # acquire extra slots and deadlock full fleet runs (#1070).
    raw = car_compression.compress_car_sp(raw, compression, parallel=False)
    key = dsfcar.key_of("FH4", spec.media)
    manifest = {
        "format": dsfcar.FORMAT,
        "format_version": dsfcar.FORMAT_VERSION,
        "key": key,
        "version": 1,
        "source": {"game": "FH4", "media": spec.media, "plate_source": "text"},
        "car": {"model_id": model_id, "host": spec.host},
        "names": {
            "display": spec.display,
            "make": spec.make,
            "model": spec.model,
            "year": spec.year,
            "maker_group": gui.dsf_make(spec.make, spec.model),
        },
        "requires": [*dsfcar.PIPELINE_REQUIRES, "hud.multi_emblem", *dsfcar.shader_requirements(raw)],
    }
    garage = dsfcar._garage_manifest_fields({"handling": {"bars": bars}, "vehicle_stats": vehicle_stats})
    if garage:
        manifest["garage"] = garage
    path = out / "packages" / (key + ".dsfcar")
    archive = None if merged_archive else (dsf, chunk)
    assets = images(out, backdrop, spec, game_emblem, fonts=fonts, logo=logo, archive=archive)
    dsfcar.write(path, manifest, raw, assets)
    errors = dsfcar.validate(path)
    if errors:
        raise ValueError(errors)
    print(path)


def inventory(cars):
    """Read each scene and palette, reporting unsupported files independently."""
    ns = reader()
    count = 0
    for path in sorted(cars.glob("*.zip")):
        if path.stem.casefold() == "shared":
            continue
        count += 1
        row = {"media": path.stem}
        try:
            with zipfile.ZipFile(path) as z, contextlib.redirect_stdout(io.StringIO()) as warnings:
                scene = scene_file(ns, z, path.stem)
                row["ordinal"] = scene.ordinal
                row["colours"] = len(palette(z.read(member(z, "ManufacturerColors.bin"))))
                row["spindles"] = sorted({m.bone_name for m in scene.part_wheels.models})
                row["animations"] = [n for n in z.namelist() if n.lower().endswith(".gr2")]
                if warnings.getvalue():
                    row["reader_warnings"] = warnings.getvalue().splitlines()
        except (ValueError, KeyError, EOFError, AttributeError, IndexError, zipfile.BadZipFile, struct.error) as exc:
            row["error"] = str(exc)
        yield row
    if not count:
        raise ValueError(f"{cars}: no FH4 car ZIPs")


def database_spec(path, media, ordinal):
    """Only use a readable local SQLite export whose two identity fields agree."""
    with fh4_db.connect(path) as db:
        return fh4_db.dimensions(db, fh4_db.car_row(db, media, ordinal))


def _archive(folder, stem):
    if not isinstance(stem, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", stem):
        raise ValueError("Supply a car media name without extension")
    matches = [p for p in folder.glob("*.zip") if p.stem.casefold() == stem.casefold()]
    if len(matches) != 1:
        raise ValueError(f"Expected one archive for {stem} in {folder}")
    return matches[0]


def _compound(cars, model, media):
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", model):
        raise ValueError(f"{media}: expected one stock tyre model, or use --tyre-model with build")
    path = _archive(cars / "_library/scene/tires", f"tire_{model}")
    with zipfile.ZipFile(path) as z:
        standard = f"tireL_{model}.modelbin"
        names = {name.casefold() for name in z.namelist()}
        # FH4 ships some dual rear wheels as separate axle models. Never
        # stretch the LF model onto the rear or accept an incomplete pair.
        if standard.casefold() not in names and f"tirelf_{model}.modelbin".casefold() in names:
            member(z, f"tireLF_{model}.modelbin")
            member(z, f"tireLR_{model}.modelbin")
            return path.stem[len("tire_") :], True
        member(z, standard)
    return path.stem[len("tire_") :], False


def _strings(cars):
    return fh4_db.Strings(cars.parent / "stripped/stringtables/EN.zip")


def _metadata(args, media, ordinal):
    if not args.db:
        if not args.make or not args.model:
            raise ValueError("Supply --make and --model with --tyre")
        tyre = tuple(args.tyre)
        rear = tuple(args.rear_tyre) if args.rear_tyre else tyre
        return args.make, args.model, args.year, tyre, rear, None, "manual"
    if args.rear_tyre:
        raise ValueError("--rear-tyre requires --tyre")
    with fh4_db.connect(args.db) as db:
        car = fh4_db.car_row(db, media, ordinal)
        year, tyre, rear, compound = fh4_db.dimensions(db, car)
        if args.year is not None and args.year != year:
            raise ValueError("Year disagrees with Data_Car")
        make, model = args.make, args.model
        provenance = args.db.name
        if not make or not model:
            make, model, _ = _strings(args.cars).names(car, make=make, model=model)
            provenance += " + EN.zip"
        if args.make:
            provenance += " + manual make"
        if args.model:
            provenance += " + manual model"
        return make, model, year, tyre, rear, compound, provenance


def _scene_spindles(scene, media) -> set[str] | None:
    if scene is None or not hasattr(scene, "part_wheels"):
        return None
    spindles = {scene_data.spindle(m.bone_name) for m in scene.part_wheels.models}
    ends = {"spindleLF", "spindleRF", "spindleLR", "spindleRR"}
    if spindles not in (ends, ends | {"spindleLM", "spindleRM"}):
        raise ValueError(f"{media}: unsupported spindles {sorted(spindles)}")
    return spindles


def _host(scene, media, database, requested, *, host_free: bool | None = None) -> tuple[int, bool]:
    """Resolve `(host_id, use_host_free)` for one FH4 scene.

    Matches `port_car` / `port_batch` semantics:
    - 4-wheel scenes default to host-free pinned to `HOST_FREE_TEMPLATE_ID` (`266`).
    - Explicit `requested` host without `host_free=True` uses legacy donor mode (`host_free=False`);
      with `host_free=True` uses host-free against template `requested`.
    - `host_free=False` (`--legacy-host`) runs per-car `host_select.rank(...)`.
    - 6-wheel scenes (`len(spindles) == 6`) always fall back to legacy 6-wheel donor selection
      because `hierarchy_gen.py` supports 4-wheel cars only.
    """
    if requested is not None and (type(requested) is not int or requested <= 0):
        raise ValueError(f"{media}: expected a positive host ID")
    if host_free is not None and type(host_free) is not bool:
        raise ValueError(f"{media}: host_free must be a boolean")
    spindles = _scene_spindles(scene, media)
    is_six_wheel = spindles is not None and len(spindles) == 6
    if is_six_wheel:
        use_host_free = False
    elif host_free is not None:
        use_host_free = host_free
    else:
        use_host_free = requested is None
    if requested is not None:
        return requested, use_host_free
    if use_host_free:
        return port_car.HOST_FREE_TEMPLATE_ID, True
    if database is None:
        raise ValueError("Supply --host with manual tyre sizes")
    with fh4_db.connect(database) as db:
        if not fh4_db.has_powertrain(db):
            raise ValueError("Automatic host selection needs a full FH4 export or an explicit --host")
    wheel_count = len(spindles) if spindles is not None else 4
    # The disc host survey lists a six-wheel hierarchy as a problem for
    # four-wheel ports. FH4 has the matching middle axle (entry.patch_hubs).
    hosts = []
    for host in host_select.survey():
        if host.get("wheels") != wheel_count:
            continue
        if wheel_count == 6 and host["problems"] == ["6 wheels"]:
            host = host | {"problems": []}
        hosts.append(host)
    info = host_select.forza_info(media, {"FH4": database}, "FH4")
    ranked = host_select.rank(info, hosts)
    if not ranked or ranked[0].excluded:
        raise ValueError(f"{media}: no compatible host with {wheel_count} wheel positions")
    return ranked[0].id, False


def _player_scene(scene):
    # All 759 player scenes contain both cockpit components. Neither the
    # traffic scenes nor the two non-player placeholders have them.
    kinds = {scene_data.part_type(m.type) for m in scene_data.stock(scene) if m.draw_groups & 1}
    return {"Dash", "Floor"} <= kinds


def _selections(args):
    if args.manifest:
        return json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    if not args.db:
        raise ValueError("Automatic selection requires --db")
    if args.car:
        return [{"media": name} for name in args.car]
    return [{"media": p.stem} for p in sorted(args.cars.glob("*.zip")) if p.stem.casefold() != "shared"]


def _cli_host_free(args) -> bool | None:
    if getattr(args, "legacy_host", False):
        return False
    if getattr(args, "_host_free_explicit", None) is True:
        return True
    return None


def specification(args):
    path = _archive(args.cars, args.car)
    with zipfile.ZipFile(path) as z:
        scene = scene_file(reader(), z, path.stem)
        ordinal = scene.ordinal
    make, display, year, tyre, rear_tyre, model, provenance = _metadata(args, path.stem, ordinal)
    if not year or not all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in (*tyre, *rear_tyre)):
        raise ValueError("Provide the model year and a positive tyre size")
    if args.tyre_model:
        model = args.tyre_model
        provenance += " + manual tyre model"
    if not model or not re.fullmatch(r"[A-Za-z0-9_-]+", model):
        raise ValueError("Supply --tyre-model from the installed tire_<model>.zip library")
    if args.db:
        model, _ = _compound(args.cars, model, path.stem)
    if any(x is not None and (not math.isfinite(x) or x <= 0) for x in (args.speed_kmh, args.tach_rpm)):
        raise ValueError("Dial endpoints must be finite and positive")
    host, use_host_free = _host(scene, path.stem, args.db, args.host, host_free=_cli_host_free(args))
    return Spec(
        path.stem,
        ordinal,
        make,
        display,
        year,
        host,
        tyre,
        model,
        provenance,
        args.speed_kmh,
        args.tach_rpm,
        rear_tyre,
        host_free=use_host_free,
    )


def fleet_specs(rows):
    """The fleet input is a JSON array of explicit report.fh4.specification records."""
    if not isinstance(rows, list) or not rows:
        raise ValueError("Supply a nonempty list of FH4 specifications")
    specs = []
    seen = set()
    for row in rows:
        try:
            spec = Spec(**row)
        except TypeError as exc:
            raise ValueError(f"Invalid specification: {exc}") from exc
        for value in (spec.media, spec.tyre_model):
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
                raise ValueError("Expected archive and tyre model names without extensions")
        if spec.media.casefold() in seen:
            raise ValueError(f"Duplicate archive {spec.media}")
        seen.add(spec.media.casefold())
        for size in (spec.tyre, spec.tyre if spec.rear_tyre is None else spec.rear_tyre):
            if not isinstance(size, list) or len(size) != 3 or not all(type(v) is int and v > 0 for v in size):
                raise ValueError(f"Invalid tyre size for {spec.media}")
        if not all(type(v) is int and v > 0 for v in (spec.year, spec.ordinal, spec.host)):
            raise ValueError(f"Invalid year, ordinal or host for {spec.media}")
        if type(spec.host_free) is not bool:
            raise ValueError(f"Invalid host_free flag for {spec.media}")
        if not all(isinstance(v, str) and v.strip() for v in (spec.make, spec.model, spec.provenance)):
            raise ValueError(f"Missing name or provenance for {spec.media}")
        for v in (spec.speed_kmh, spec.tach_rpm):
            if v is not None and (type(v) not in (int, float) or not math.isfinite(v) or v <= 0):
                raise ValueError(f"Invalid dial endpoint for {spec.media}")
        specs.append(spec)
    return specs


def _stock_car(cars, ns, db, strings, database, row, *, skip_split_tyres, players_only, host_free=None):
    path = _archive(cars, row.get("media"))
    with zipfile.ZipFile(path) as z, contextlib.redirect_stdout(io.StringIO()) as warnings:
        scene = scene_file(ns, z, path.stem)
        ordinal = scene.ordinal
    expected = row.get("ordinal", ordinal)
    if type(expected) is not int or expected != ordinal:
        raise ValueError(f"{path.stem}: expected ordinal {expected}, found {ordinal}")
    car = fh4_db.car_row(db, path.stem, ordinal)
    if players_only and not _player_scene(scene):
        return None, {"media": path.stem, "ordinal": ordinal, "skipped": "no stock player dashboard and floor"}
    make, model, short = strings.names(car)
    year, front, rear, compound = fh4_db.dimensions(db, car)
    model_name, split = _compound(cars, compound, path.stem)
    requested_hf = host_free if host_free is not None else row.get("host_free")
    host, use_host_free = _host(scene, path.stem, database, row.get("host"), host_free=requested_hf)
    spec = Spec(
        path.stem,
        ordinal,
        make,
        model,
        year,
        host,
        list(front),
        model_name,
        database.name + " + EN.zip",
        row.get("speed_kmh"),
        row.get("tach_rpm"),
        list(rear),
        host_free=use_host_free,
    )
    report = {"media": path.stem, "model_short": short, "rows": fh4_db.source_rows(db, car)}
    if warnings.getvalue():
        report["reader_warnings"] = warnings.getvalue().splitlines()
    if split and skip_split_tyres:
        report["skipped"] = f"{model_name} uses separate front and rear tyres"
    return asdict(spec), report


def stock(cars, database, rows, out, *, skip_split_tyres=False, players_only=False, host_free=None):
    """Refresh source metadata, retaining only the selected hosts and measured dial endpoints."""
    if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Supply a nonempty list of FH4 selections with media names")
    ns = reader()
    strings = _strings(cars)
    with fh4_db.connect(database) as db:
        pairs = [
            _stock_car(
                cars,
                ns,
                db,
                strings,
                database,
                row,
                skip_split_tyres=skip_split_tyres,
                players_only=players_only,
                host_free=host_free,
            )
            for row in rows
        ]
    specs = [spec for spec, entry in pairs if "skipped" not in entry]
    reports = [entry for _, entry in pairs]
    if not specs:
        raise ValueError("No buildable player cars in this selection")
    checked = fleet_specs(specs)
    manifest = json.dumps(specs, indent=2, allow_nan=False)
    report = json.dumps(reports, indent=2, allow_nan=False)
    out.mkdir(parents=True, exist_ok=False)
    (out / "stock.json").write_text(report, encoding="utf-8")
    (out / "specifications.json").write_text(manifest, encoding="utf-8")
    for entry in reports:
        if "skipped" in entry:
            print(f"Skipped {entry['media']}: {entry['skipped']}")
    print(f"Prepared {len(specs)} of {len(reports)} specifications in {out}")
    return checked


def _release_car():
    from dsfforza.convert import trim_art
    from dsfforza.convert.forza2dsf import wheels

    port_batch._clear_car_caches()
    # These retry caches hold strong references to the car's sections, including
    # all FH4 LOD0 vertices, long after the final LOD attempt.
    wheels._ARCH_BODY_CACHE.clear()
    wheels._ARCH_TREE_CACHE.clear()
    trim_art._SPLIT_TRIM_CACHE.clear()
    gc.collect()
    if sys.platform == "linux":
        import ctypes

        with contextlib.suppress(OSError, AttributeError):
            ctypes.CDLL("libc.so.6").malloc_trim(0)


def _init_fleet_worker(cars, backdrop, game_emblem, worker_count: int) -> None:
    _limit_blas_threads()
    gentle.set_idle()
    if worker_count > 1:
        os.environ[fh4_sound._VGMSTREAM_WORKERS_ENV] = "1"
    inputs = _package_inputs(cars)
    inputs.__dict__["backdrop"] = backdrop
    inputs.__dict__["game_emblem"] = game_emblem


def _fleet_worker(task):
    import traceback

    cars, out, spec, database, compression = task
    _limit_blas_threads()
    gentle.set_idle()
    folder = out / "work" / spec.media
    with (
        (out / (spec.media + ".log")).open("w", encoding="utf-8") as log,
        contextlib.redirect_stdout(log),
        contextlib.redirect_stderr(log),
    ):
        try:
            build_package(cars, folder, spec, database, previews=False, compression=compression)
            (path,) = (folder / "packages").glob("*.dsfcar")
            path.replace(out / "packages" / path.name)
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - port_car reports conversion errors via SystemExit
            traceback.print_exc()
            return spec.media, f"{type(exc).__name__}: {exc}"
        finally:
            _release_car()
    return spec.media, None


def fleet(cars, out, specs, jobs, database=None, *, prepared=False, compression=car_compression.DEFAULT, progress=None):
    import multiprocessing

    compression = car_compression.normalize_mode(compression)
    if jobs < 1 or not specs:
        raise ValueError("Expected a positive job count and at least one car")
    if not prepared:
        out.mkdir(parents=True, exist_ok=False)
    (out / "packages").mkdir()
    # Set single-thread BLAS env vars before spawning workers so child processes
    # initialize OpenBLAS single-threaded on import instead of spinning across cores.
    _limit_blas_threads()
    worker_count = min(jobs, len(specs))
    # Prewarm shared backdrop and game emblem once in the parent to avoid an N-worker
    # cold backdrop thundering herd and redundant Anthem.zip decodes.
    backdrop, _ = gui.vanilla_backdrop_with_coverage(jobs=min(worker_count, 8), cache_dir=gui.CACHE, fill_unknown=True)
    game_emblem = emblem(cars)
    results = {}
    with multiprocessing.get_context("spawn").Pool(
        worker_count,
        initializer=_init_fleet_worker,
        initargs=(cars, backdrop, game_emblem, worker_count),
        maxtasksperchild=FLEET_MAX_TASKS_PER_CHILD,
    ) as pool:
        for name, failure in pool.imap_unordered(
            _fleet_worker, ((cars, out, spec, database, compression) for spec in specs)
        ):
            results[name] = failure
            if progress:
                progress(len(results), len(specs), name, failure)
            print(f"{len(results)}/{len(specs)} {name} {'FAILED' if failure else 'OK'}", flush=True)
    (out / "results.json").write_text(json.dumps(results, indent=2, sort_keys=True), encoding="utf-8")
    if failures := sum(v is not None for v in results.values()):
        raise ValueError(f"{failures} cars failed. See {out / 'results.json'} and the individual logs")

    with jobpool.acquire("FH4 packages"):
        _install_manifest(out, specs)


def _install_manifest(out, specs):
    # Match stage()'s package-only build layout. The installer verifies
    # that the stock archive used by the converter matches DSF 1.04.
    from dsfforza.build import install_ops

    with game_paths.vanilla(None, quiet=True).open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest().upper()
    rows = [{"game": "FH4", "media": spec.media} for spec in specs]
    manifest = out / "dngvehicles.json"
    manifest.write_text(json.dumps({"cars": rows, "vanilla_sha256": digest}, indent=2), encoding="utf-8")
    try:
        install_ops.check_build_packages(out)
    except install_ops.InstallError as error:
        manifest.unlink()
        raise ValueError(str(error)) from error


def build_package(
    cars, out, spec, database=None, *, previews=True, compression=car_compression.DEFAULT, merged_archive=False
):
    compression = car_compression.normalize_mode(compression)
    inputs = _PackageInputs(cars) if merged_archive else _package_inputs(cars)
    # A cold backdrop recovery takes its own jobpool slot.
    backdrop = inputs.backdrop
    # Peak private memory during the FH4 fleet trial exceeded the disc
    # worker allowance (1.1 GiB observed on the Lancer Evolution IX).
    with jobpool.acquire("FH4 " + spec.media, 1400 << 20):
        game_emblem = inputs.game_emblem
        chunk, dsf, bars = run(cars, out, spec, database, previews=previews, merged_archive=merged_archive)
        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        vsct = port_car.vsct_spec_from_dict(report.get("vsct"))
        icons = ()
        if database is not None:
            with fh4_db.connect(database) as db:
                icons = fh4_db.maker_icons(db, spec.media, spec.ordinal)
        package(
            chunk,
            dsf,
            out,
            backdrop,
            spec,
            game_emblem,
            bars,
            compression=compression,
            vsct=vsct,
            vehicle_stats=report.get("vehicle_stats"),
            fonts=cars.parent / "ui/Fonts.zip",
            logo=fh4_badges.maker_logo(cars, icons),
            merged_archive=merged_archive,
        )


def _add_host_free_args(cmd: argparse.ArgumentParser) -> None:
    hf_group = cmd.add_mutually_exclusive_group()
    hf_group.add_argument(
        "--host-free",
        dest="_host_free_explicit",
        action="store_true",
        default=None,
        help=f"single-template host-free build against {port_car.HOST_FREE_TEMPLATE_ID} Desanne with "
        f"fallback VSRT {port_car.HOST_FREE_SOUND_FALLBACK_ID} (default for 4-wheel cars; pass alongside "
        "--host ID to run host-free against template ID; #903)",
    )
    hf_group.add_argument(
        "--legacy-host",
        action="store_true",
        help="opt out of host-free mode and use per-car vanilla host selection (host_select.py) "
        "with donor hierarchy, plates, crush/UV1, VSCT, vehicleStats, and VO3D",
    )


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="command", required=True)
    mix = commands.add_parser("stage", help="Create an install-only build, preferring FH4 for matching media names")
    mix.add_argument("--base", type=Path, required=True, help="Existing package build")
    mix.add_argument("--out", type=Path, required=True, help="Fresh staging directory")
    mix.add_argument(
        "--roster-state",
        type=Path,
        help="Saved manager.json. Cap the roster to available IDs and prepare an explicit replacement ID map",
    )
    mix.add_argument("packages", nargs="+", type=Path, help="Package files or directories of FH4 packages")
    survey = commands.add_parser("list", help="Read scene identity, palette counts, spindles and clips as JSON")
    build = commands.add_parser("build", help="Build one standalone car from FH4 stock models")
    batch = commands.add_parser("fleet", help="Build an installable FH4 fleet from local archives or specifications")
    batch.add_argument("--out", type=Path, required=True, help="Fresh fleet output directory")
    batch.add_argument("--jobs", type=int, default=1)
    batch.add_argument("--db", type=Path, help="Full FH4 SQLite export for handling and engine audio")
    refresh = commands.add_parser("stock", help="Refresh fleet metadata from a readable FH4 SQLite export")
    for cmd in (batch, refresh):
        selection = cmd.add_mutually_exclusive_group(required=True)
        selection.add_argument("--manifest", type=Path, help="JSON selection for stock, full specifications for fleet")
        selection.add_argument("--all", action="store_true", help="Discover local player scenes with --db")
        selection.add_argument("--car", action="append", help="Archive stem to build with --db, repeatable")
    for cmd in (build, batch, refresh):
        _add_host_free_args(cmd)
    for cmd in (build, batch):
        car_compression.add_option(cmd)
    refresh.add_argument("--db", type=Path, required=True)
    refresh.add_argument(
        "--skip-split-tyres",
        action="store_true",
        help="Keep separate LF/LR tyre models in stock.json only and list the omitted cars",
    )
    refresh.add_argument(
        "--out", type=Path, required=True, help="Fresh directory for specifications.json and stock.json"
    )
    for cmd in (survey, build, batch, refresh):
        cmd.add_argument("cars", type=Path, help="FH4 media/cars folder")
    build.add_argument("--car", required=True, help="Archive stem, as listed")
    build.add_argument("--out", type=Path, required=True, help="Fresh local output directory")
    build.add_argument(
        "--host",
        type=int,
        help=f"DSF base vehicle (default: host-free template {port_car.HOST_FREE_TEMPLATE_ID} for 4-wheel cars, "
        "or per-car host_select.py with --legacy-host / 6-wheel cars; explicit --host implies donor mode unless "
        "paired with --host-free)",
    )
    build.add_argument("--make", help="Required with --tyre. Overrides the localized FH4 name with --db")
    build.add_argument("--model", help="Required with --tyre. Overrides the localized FH4 name with --db")
    build.add_argument("--year", type=int, help="Required with --tyre")
    src = build.add_mutually_exclusive_group(required=True)
    src.add_argument(
        "--tyre", type=int, nargs=3, metavar=("MM", "ASPECT", "INCHES"), help="Front tyre, also rear by default"
    )
    build.add_argument(
        "--rear-tyre", type=int, nargs=3, metavar=("MM", "ASPECT", "INCHES"), help="Rear size with --tyre"
    )
    src.add_argument(
        "--db", type=Path, help="Full FH4 export enables handling and sound. Partial exports supply metadata only"
    )
    build.add_argument(
        "--tyre-model", help="Installed tire_<model>.zip suffix, required without a stock database selection"
    )
    build.add_argument(
        "--speed-kmh", type=float, help="Printed speedometer end value converted to km/h, enables the needle"
    )
    build.add_argument("--tach-rpm", type=float, help="Printed tachometer end value in RPM, enables the needle")
    return p


def _fleet_command(args):
    if args.jobs < 1 or args.out.exists():
        raise ValueError("Supply a positive job count and a fresh fleet output directory")
    cli_hf = _cli_host_free(args)
    if args.manifest:
        if cli_hf is not None:
            raise ValueError("--host-free and --legacy-host cannot be combined with --manifest")
        specs = fleet_specs(_selections(args))
    else:
        with jobpool.acquire("FH4 stock"):
            specs = stock(
                args.cars,
                args.db,
                _selections(args),
                args.out / "stock",
                players_only=args.all,
                host_free=cli_hf,
            )
    fleet(
        args.cars,
        args.out,
        specs,
        args.jobs,
        args.db,
        prepared=not args.manifest,
        compression=args.car_compression,
    )


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    gentle.set_idle()
    _limit_blas_threads()
    try:
        if args.command == "stage":
            with jobpool.acquire("FH4 roster"):
                packages = [item for p in args.packages for item in (sorted(p.glob("*.dsfcar")) if p.is_dir() else [p])]
                stage(args.base, packages, args.out, roster_state=args.roster_state)
            return
        if args.command == "list":
            with jobpool.acquire("FH4 inventory"):
                print(json.dumps(list(inventory(args.cars)), indent=2))
            return
        if args.command == "stock":
            with jobpool.acquire("FH4 stock"):
                stock(
                    args.cars,
                    args.db,
                    _selections(args),
                    args.out,
                    skip_split_tyres=args.skip_split_tyres,
                    players_only=args.all,
                    host_free=_cli_host_free(args),
                )
            return
        if args.command == "fleet":
            _fleet_command(args)
            return
        with jobpool.acquire("FH4 metadata"):
            spec = specification(args)
        build_package(args.cars, args.out, spec, args.db, compression=args.car_compression, merged_archive=True)
    except (OSError, ValueError, KeyError, sqlite3.Error, zipfile.BadZipFile, struct.error) as exc:
        p.error(str(exc))
