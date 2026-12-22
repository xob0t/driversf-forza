"""Survey local FH4 car archives or build an experimental standalone DSF car package."""

import argparse
import contextlib
import io
import json
import math
import re
import shutil
import sqlite3
import struct
import zipfile
from dataclasses import asdict
from pathlib import Path

from PIL import Image

from dsfforza import REPO
from dsfforza.build import car_package, dsfcar, gentle, jobpool, port_batch, port_car
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.fh4 import SIZE, Spec, member, palette, read_car, reader, scene_file
from dsfforza.formats.chnk import read_chunk, write_chunk
from dsfforza.game import game_paths
from dsfforza.game import gui_assets as gui

SPOOL = 1  # single new model in the standalone merged archive


def run(cars, out, spec):
    out.mkdir(parents=True, exist_ok=False)
    work = out / "work"
    work.mkdir()
    folder = out / spec.media
    folder.mkdir()
    car, dims, sheets, tracks = read_car(cars, folder, spec)
    colours, dials = car.scene.colours, car.scene.gauges
    print(dims, colours)
    print({s.name: sum(len(m.indices) // 3 for m in s.subsections if m.lod == 1) for s in car.sections})
    dsf = game_paths.vanilla(None)
    dest = out / "dngvehicles.sp"
    args = port_car.build_parser().parse_args(
        [
            "--dsf",
            str(dsf),
            "--out",
            str(dest),
            "--car",
            spec.media,
            "--vehicle-buffer",
            "--no-handling",
            "--no-forza-sound",
            "--damage",
            "hull",
            "--glass-links",
        ]
    )
    chunk = work / (spec.media + ".chnk")
    with dsf.open("rb") as stream:
        root = read_chunk(stream, 0)
        entries = root.entries
        limits = port_car.build_limits(stream, entries, args)
        with fm.scene_atlas(folder, SIZE, SIZE, sheets.raw):
            clones, report = port_car.build_car(
                stream, entries, spec.host, SPOOL, car, dims, args, *limits, print, game="FH4"
            )
        report["fh4"] = {
            "specification": asdict(spec),
            "unresolved_swatches": sorted(sheets.unresolved),
            "dial_sweeps": {k: g.sweep_deg for k, (g, _) in dials.items()},
            "lamp_hinges": {k: p for k, (p, _) in tracks.items()},
        }
        lamps = report.get("lights", {}).get("lamps", [])
        functions = {x["function"] for x in lamps}
        missing = sorted({"head", "tail", "indicator", "reverse"} - functions)
        report["fh4"]["missing_lamp_functions"] = missing
        (out / "report.json").write_text(json.dumps(report, indent=2, default=str))
        if missing:
            print("Incomplete FH4 lamp mapping:", ", ".join(missing))
        if not lamps or not report.get("cockpit", {}).get("interior"):
            raise ValueError("No mapped lamps or driver interior. See report.json")
        if tracks and len(report["damage"].get("independent_panels", {}).get("groups", ())) != len(tracks):
            raise ValueError("Missing independent headlamp panels")
        if colours and not report.get("paint", {}).get("installed"):
            raise ValueError("No manufacturer palette installed")
        with chunk.open("wb") as handle:
            write_chunk(handle, stream, clones, root.version)
        port_car.clone_vehicle.register_clones(stream, entries, clones, spec.host, SPOOL)
        memo = {}
        version = port_car.vehicle_spool.output_version(entries, memo, merged=True)
        with dest.open("wb") as handle:
            write_chunk(handle, stream, entries, version, memo)
    ok, text = port_car.run_lint(dest, SPOOL, dsf, spec.host)
    print(text)
    if not ok:
        raise ValueError("Archive lint failed")
    (out / "dngvehicles.lua").write_text(
        port_car.lua_snippet(
            {
                "archive": "dngvehicles.sp",
                "cars": [
                    {
                        "host": spec.host,
                        "spool_id": SPOOL,
                        "media": spec.media,
                        "name": spec.display,
                        "make": spec.make,
                        "model": spec.model,
                        "year": spec.year,
                        "game": "FH4",
                    }
                ],
            }
        )
    )
    return chunk, dsf


def template():
    with gui.vanilla_file("Install/gui.sp").open("rb") as stream:
        return gui.find_picture(stream, read_chunk(stream, 0, depth=0), "nissan_370z")


def emblem(cars):
    """Decode the vertical FH4 title mark from the game's UI archive, independent of the marque."""

    folder = cars.parent / "ui/textures"
    for path in (folder / "hires/data_bound/Anthem.zip", folder / "data_bound/Anthem.zip"):
        if path.is_file():
            with zipfile.ZipFile(path) as z:
                name = member(z, "Icons/Anthem-Logo-Vert.swatchbin")
                ns = reader()
                ns["open"] = lambda key, *_args: io.BytesIO(z.read(key))
                texture = ns["Texture"](name)
                texture.deserialize()
                image = Image.open(io.BytesIO(texture.buffer)).convert("RGBA")
                logo = gui.Image(*image.size, image.tobytes())
                return gui.picture_dds(gui.forza_emblem_image(logo), template())
    raise FileNotFoundError("FH4 ui/textures/data_bound/Anthem.zip is required for the garage emblem")


def preferred(base, additions):
    """Keep unrelated package keys. Replace every same-media edition with one FH4 entry."""
    media = set()
    for row in additions:
        name = row["media"].casefold()
        if row["game"] != "FH4" or name in media:
            raise ValueError(f"Expected one FH4 package per media name: {name}")
        media.add(name)
    return [row for row in base if row["media"].casefold() not in media] + additions


def stage(base, packages, out):
    """Prepare an install-only roster. Never write to the input build or the game."""
    from dsfforza.build import install_ops

    files, manifest = install_ops.check_build_packages(base)
    sources = {path.stem: path for path in files}
    additions = []
    title_marks = set()
    for path in packages:
        errors = dsfcar.validate(path)
        if errors:
            raise ValueError(f"{path}: {errors}")
        data, _, images = dsfcar.read(path)
        source = data["source"]
        if "hud.multi_emblem" not in data["requires"]:
            raise ValueError(f"Rebuild {path.name} with FH4 emblem support")
        title_marks.add(images.get(dsfcar.EMBLEM))
        if len(title_marks) > 1:
            raise ValueError("FH4 packages use inconsistent game emblems")
        if data["key"] != dsfcar.key_of("FH4", source["media"]) or dsfcar.EMBLEM not in images:
            raise ValueError(f"Expected an FH4 car with game emblem: {path}")
        additions.append({"game": source["game"], "media": source["media"], "name": data["names"]["display"]})
        sources[data["key"]] = path
    selected = preferred(manifest["cars"], additions)
    out.mkdir(parents=True, exist_ok=False)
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


def images(out, backdrop, spec, game_emblem):

    # A wheel centre can identify a sub-brand. Use the DSF maker fallback
    # consistently across the group until we have FH4 manufacturer artwork.
    badge = gui.badge_glyph(gui.maker_badge(gui.dsf_make(spec.make, spec.model)))
    images = {dsfcar.BADGE: dsfcar._png_bytes(badge)}
    images[dsfcar.EMBLEM] = game_emblem
    plate = gui.nameplate(spec.model)
    scene = gui.render_car(out / "dngvehicles.sp", SPOOL)
    images[dsfcar.PICTURE] = gui.finish_picture(scene, badge, plate, backdrop, template(), out / "garage.png")
    images[dsfcar.PLATE] = dsfcar._png_bytes(plate)
    return images


def package(chunk, dsf, out, backdrop, spec, game_emblem):
    model_id, raw = car_package.make_bytes(chunk, None, spec.host, dsf)
    key = dsfcar.key_of("FH4", spec.media)
    manifest = {
        "format": dsfcar.FORMAT,
        "format_version": dsfcar.FORMAT_VERSION,
        "key": key,
        "version": 1,
        "source": {"game": "FH4", "media": spec.media},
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
    path = out / "packages" / (key + ".dsfcar")
    dsfcar.write(path, manifest, raw, images(out, backdrop, spec, game_emblem))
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
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(
            """SELECT Year,FrontTireWidthMM,FrontTireAspect,FrontWheelDiameterIN,
        RearTireWidthMM,RearTireAspect,RearWheelDiameterIN FROM Data_Car
        WHERE Id=? AND MediaName=? COLLATE NOCASE""",
            (ordinal, media),
        ).fetchall()
        if len(rows) != 1:
            raise ValueError(f"No unique Data_Car match for {media} ordinal {ordinal}")
        year, *sizes = rows[0]
        if sizes[:3] != sizes[3:]:
            raise ValueError("Staggered tyre sizes need separate front and rear wheel support")
        columns = {row[1].lower() for row in db.execute("PRAGMA table_info(List_UpgradeTireCompound)")}
        compound = None
        if "tiremodelname" in columns:
            stock = db.execute(
                "SELECT DISTINCT TireModelName FROM List_UpgradeTireCompound WHERE Ordinal=? AND IsStock=1", (ordinal,)
            ).fetchall()
            if len(stock) == 1:
                compound = stock[0][0]
        return year, tuple(sizes[:3]), compound


def specification(args):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.car):
        raise ValueError("Supply a car media name without extension")
    matches = [p for p in args.cars.glob("*.zip") if p.stem.casefold() == args.car.casefold()]
    if len(matches) != 1:
        raise ValueError(f"Expected one archive for {args.car}")
    path = matches[0]
    with zipfile.ZipFile(path) as z:
        ordinal = scene_file(reader(), z, args.car).ordinal
    if args.db:
        year, tyre, model = database_spec(args.db, args.car, ordinal)
        if args.year is not None and args.year != year:
            raise ValueError("Year disagrees with Data_Car")
        provenance = args.db.name
    else:
        year, tyre, model = args.year, tuple(args.tyre), None
        provenance = "manual"
    if not year or not all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in tyre):
        raise ValueError("Provide the model year and a positive tyre size")
    if args.tyre_model:
        model = args.tyre_model
        provenance += " + manual tyre model"
    if not model or not re.fullmatch(r"[A-Za-z0-9_-]+", model):
        raise ValueError("Supply --tyre-model from the installed tire_<model>.zip library")
    if any(x is not None and (not math.isfinite(x) or x <= 0) for x in (args.speed_kmh, args.tach_rpm)):
        raise ValueError("Dial endpoints must be finite and positive")
    return Spec(
        path.stem,
        ordinal,
        args.make,
        args.model,
        year,
        args.host,
        tyre,
        model,
        provenance,
        args.speed_kmh,
        args.tach_rpm,
    )


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="command", required=True)
    mix = commands.add_parser("stage", help="Create an install-only build, preferring FH4 for matching media names")
    mix.add_argument("--base", type=Path, required=True, help="Existing package build")
    mix.add_argument("--out", type=Path, required=True, help="Fresh staging directory")
    mix.add_argument("packages", nargs="+", type=Path)
    survey = commands.add_parser("list", help="Read scene identity, palette counts, spindles and clips as JSON")
    build = commands.add_parser("build", help="Build one standalone car from FH4 stock models")
    for cmd in (survey, build):
        cmd.add_argument("cars", type=Path, help="FH4 media/cars folder")
    build.add_argument("--car", required=True, help="Archive stem, as listed")
    build.add_argument("--out", type=Path, required=True, help="Fresh local output directory")
    build.add_argument("--host", type=int, required=True, help="Vanilla DSF host for physics and sound")
    build.add_argument("--make", required=True)
    build.add_argument("--model", required=True)
    build.add_argument("--year", type=int, help="Required with --tyre")
    src = build.add_mutually_exclusive_group(required=True)
    src.add_argument("--tyre", type=int, nargs=3, metavar=("MM", "ASPECT", "INCHES"), help="Same size front and rear")
    src.add_argument("--db", type=Path, help="Readable SQLite Data_Car table with matching media and ordinal")
    build.add_argument(
        "--tyre-model", help="Installed tire_<model>.zip suffix, required without a stock database selection"
    )
    build.add_argument(
        "--speed-kmh", type=float, help="Printed speedometer end value converted to km/h, enables the needle"
    )
    build.add_argument("--tach-rpm", type=float, help="Printed tachometer end value in RPM, enables the needle")
    return p


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    gentle.set_idle()
    try:
        if args.command == "stage":
            with jobpool.acquire("FH4 roster"):
                stage(args.base, args.packages, args.out)
            return
        if args.command == "list":
            with jobpool.acquire("FH4 inventory"):
                print(json.dumps(list(inventory(args.cars)), indent=2))
            return
        with jobpool.acquire("FH4 car", port_batch.WORKER_RAM):
            spec = specification(args)
            game_emblem = emblem(args.cars)
            chunk, dsf = run(args.cars, args.out, spec)

        backdrop, _ = gui.vanilla_backdrop_with_coverage(
            jobs=1, cache_dir=REPO / "out" / "fh4-gui-cache", fill_unknown=True
        )
        with jobpool.acquire("FH4 garage", port_batch.WORKER_RAM):
            package(chunk, dsf, args.out, backdrop, spec, game_emblem)
    except (OSError, ValueError, KeyError, sqlite3.Error, zipfile.BadZipFile, struct.error) as exc:
        p.error(str(exc))
