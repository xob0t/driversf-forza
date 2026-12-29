"""Port Forza cars (FH1, FM4) into Driver: San Francisco's vehicle archive.

    uv run dsff port_car --dsf "$DSF_GAME_DIR/Install/dngvehicles.sp" \\
        --out out/ported.sp --car NIS_370Z_10 --car BMW_M5_12@fh1 --car NIS_SkylineGTR_93@fm4

For each --car NAME[@fh1|@fm4]:

1. Find it on the user's discs (assets/*.iso, src/dsfforza/build/forza_roster.py). Without
   a suffix, a player-selectable source (`Source.playable`, Data_Car IsDrivable/IsSelectable)
   is preferred over a non-selectable AI-traffic stub, then FH1 when the car is on both
   games' discs; @fm4 or @fh1 picks that game explicitly (disc 1 zips or disc 2 packs).
2. Extract the main and cockpit carbins, the nodamage/Lights atlases and
   their LOD0 versions, interior_LOD0, MAXData.xml and carattribs.xml into
   out/cache/<game>/<NAME>/ (once; re-extracted when this list grows), and
   the game's gamedb.slt (cockpit eye point).
3. Clone the host under the next free base ID from --first-id (IDs below 1000
   that no vehicle uses). --host auto (default) picks the most similar vanilla car
   per Forza car (src/dsfforza/build/host_select.py: same model, engine for the sound, body,
   size, era; research/hosts.md); --host N forces one (266 = ASYM Desanne, the
   host of every earlier port). --sound-host N|auto takes the engine sound
   (NONR/VSRT) from another vanilla car (untested in game). Give the
   clone's resources and MODL parts fresh UIDs (clone_vehicle.renew_uids) so
   several ported cars, and the host itself, can be loaded together. Shared
   part UIDs made a ported car render as the host once the host's entries
   were loaded too (research/in-game-tests.md).
4. Convert with forza2dsf.convert: hollow full entry (Forza LOD 3/4/5 for DSF
   masks 4/8/16, LOD 5 shadow), clean exterior from LOD 1, the car's atlases
   in the host's chassis texture (replace mode), host materials kept, merged
   submodels. This is the configuration confirmed in game for the 370Z.
   --vehicle-buffer selects the plugin's 32 MiB read capacity and 2K primary
   atlases unless a smaller --mdxn-limit is set. If an entry is over the size
   limits, coarser LODs are tried in turn.
   The interior entry is rebuilt from the car's cockpit carbin, with the
   steering hinge, gauges and head camera moved (src/dsfforza/convert/cockpit/; not yet
   tested in game; --no-cockpit keeps the host's interior). If that interior
   can't fit, the host's is kept.
5. Engine sound (src/dsfforza/convert/engine_sound.py, research/engine-sound.md; untested in
   game): the car's own Forza engine loops (its ET/HT files, EngAmb loops for
   set A, Exh for set B) go into a vanilla template bank with the 370Z layout,
   the best engine match first, with retuned pitch and crossfade curves,
   VSVH+4C from the cylinder count and fresh Wwise IDs in the car's own
   ID-neutral namespace (derived from game and media). Templates and shorter
   loops are tried until the NONR fits.
   When the car's Forza audio can't be resolved or nothing fits, the host's
   (or --sound-host's) sound stays, and the reason is logged and reported.
   Previews: <out>-sound/<media>/ (sweep_new.wav, sweep_template.wav, wav/).
   --no-forza-sound turns the step off.

Then the archive is written and every car is checked: no resource or MODL part
UID it defines is defined by another vehicle (before writing), and
src/dsfforza/formats/upvh.py lint (hierarchy and MODL consistency, UID shape, and no
reference to a UID only another vehicle defines). Two files go next to it:
<out>.json (manifest: car -> spool IDs, host, source disc, LODs, placement,
sizes) and <out>.lua (vehicleStats entries copied from the host, for the Lua
probe; --install-lua also copies it to tools/game/lua/dsfcars/ported.lua).

Size limits (research/spool-limits.md): each entry's NONR must fit the
per-kind NONR buffer in the SSLP header (+0x08 + 4 * kind; the game memcpy's
without a check). The rounded read must fit the selected vehicle buffer.
Standalone builds also cap MDXN at the vanilla maximum of its kind unless
--mdxn-limit or --vehicle-buffer raises it.

Wheel placement (research/forza-sources.md): Forza's front is at -z and
DSF's at +z, so the car is turned 180 degrees about y and translated. The wheelbase and
its midpoint come from the game's gamedb.slt Data_CarBody (row Data_Car.Id * 1000; every
roster car), track and ride height from Physics/MAXData.xml, which every FH1 and FM4 car
on the discs has (except FH1's NIS_Leaf_11: all from the gamedb); forza2dsf.car_dims.
Tyre radius and width are measured on the car's wheel model. The hubs in the host's UPVH
are moved to match.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import json
import os
import re
import sqlite3
import struct
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from xml.etree import ElementTree as ET

from dsfforza import REPO, _accel
from dsfforza.build import (
    _fs,
    clone_vehicle,
    gentle,
    handling,
    spool_limits,
)
from dsfforza.build.forza_roster import (
    Source,
    cached_gamedb,
    choose_source,
    classify,
    default_images,
    open_package,
    read_stock_wheels,
    roster,
    scan_cache,
)
from dsfforza.convert import (
    HD_ATLAS_SIZE,
    cockpit,
    dsf_materials,
    forza2dsf,
)
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.forza2dsf import calipers
from dsfforza.formats import forza_animation, vehicle_spool
from dsfforza.formats.chnk import ENTRY_LIMIT, entry_size, layout, read_chunk, write_chunk
from dsfforza.formats.forzazip import ForzaZip
from dsfforza.formats.vehicle_mesh import child, payload
from dsfforza.formats.xiso import XIso
from dsfforza.game import game_paths


def write_atomic(path: Path | str, data: bytes | str) -> None:
    """Atomic cache write (keeps the existing copy if another worker holds it open)."""
    _fs.write_atomic(path, data, keep_if_locked=True)


GAME_PREFERENCE = ("FH1", "FM4")
# Single-template host for host-free mode (default): 266 = ASYM Desanne, the best-documented
# four-door vanilla vehicle with all standard panel roles and no animation or marker quirks
# (research/host-free.md, #903).
HOST_FREE_TEMPLATE_ID = 266
# Fallback VSRT for host-free builds when --sound-host is not explicitly set:
# 236 = Pontiac Trans Am 1980 (284,384 bytes = 0x456E0, VSVH+SBAK only, no GRBK; measured in
# vanilla Install/dngvehicles.sp). Template 266 (ASYM Desanne) carries a 408,592-byte (0x63C10,
# VSVH+SBAK+GRBK) VSRT — the 2nd largest in all 150 vanilla vehicles — leaving only 37,872 bytes
# (36,848 before paint's 0x400 margin) under the 0x6D000 (446,464 B) SSLP NONR buffer, which
# truncates factory paint palettes before fit_forza_sound runs and overflows active-spoiler cars
# when Forza sound is unavailable. Swapping to 236's VSRT before forza2dsf.convert frees
# 124,208 bytes (~162 KB headroom) while keeping VSVH+0 matching the clone spool ID.
HOST_FREE_SOUND_FALLBACK_ID = 236
FULL_LADDER = ("4:3,8:4,16:5", "4:4,8:4,16:5", "4:4,8:5,16:5", "4:5,8:5,16:5")
EXTERIOR_LADDER = (1, 2, 3, 4)
SHADOW_LOD = 5
STATIC_READ_BUFFER = vehicle_spool.STATIC_READ_BUFFER
# Car files the conversion reads; matched case-insensitively against the car's
# folder in the zip. The carbin is required, the rest are used when present.
WANTED = (
    "{name}.carbin",
    "nodamage.xds",
    "lights.xds",
    "physics/maxdata.xml",
    "carattribs.xml",
    "shadersettings.xml",
    # cockpit (src/dsfforza/convert/cockpit/): interior entry, gauges, head camera
    "{name}_cockpit.carbin",
    "nodamage_lod0.xds",
    "lights_lod0.xds",
    "interior_lod0.xds",
)

MAKES = {
    "ACU": "Acura",
    "ALF": "Alfa Romeo",
    "AMC": "AMC",
    "ASC": "Ascari",
    "AST": "Aston Martin",
    "AUD": "Audi",
    "AUS": "Austin",
    "BEN": "Bentley",
    "BER": "Bertone",
    "BMW": "BMW",
    "BUG": "Bugatti",
    "BUI": "Buick",
    "BUS": "Bus",
    "CAD": "Cadillac",
    "CHE": "Chevrolet",
    "CHR": "Chrysler",
    "CIT": "Citroen",
    "DEL": "DeLorean",
    "DET": "De Tomaso",
    "DEV": "Devon",
    "DOD": "Dodge",
    "EAG": "Eagle",
    "FER": "Ferrari",
    "FIA": "Fiat",
    "FOR": "Ford",
    "GMC": "GMC",
    "GUM": "Gumpert",
    "HEN": "Hennessey",
    "HOL": "Holden",
    "HON": "Honda",
    "HUM": "Hummer",
    "HYU": "Hyundai",
    "INF": "Infiniti",
    "JAG": "Jaguar",
    "JOS": "Joss",
    "KEN": "Kenworth",
    "KIA": "Kia",
    "KOE": "Koenigsegg",
    "LAM": "Lamborghini",
    "LAN": "Lancia",
    "LEX": "Lexus",
    "LOT": "Lotus",
    "LR": "Land Rover",
    "MAS": "Maserati",
    "MAZ": "Mazda",
    "MCL": "McLaren",
    "MER": "Mercedes-Benz",
    "MIN": "MINI",
    "MIT": "Mitsubishi",
    "MOR": "Morgan",
    "MOS": "Mosler",
    "MRC": "Mercury",
    "NIS": "Nissan",
    "NOB": "Noble",
    "OLD": "Oldsmobile",
    "OPE": "Opel",
    "PAG": "Pagani",
    "PAN": "Panoz",
    "PEU": "Peugeot",
    "PLY": "Plymouth",
    "PON": "Pontiac",
    "RAD": "Radical",
    "REN": "Renault",
    "ROS": "Rossion",
    "RUF": "RUF",
    "SAA": "Saab",
    "SAL": "Saleen",
    "SAT": "Saturn",
    "SCI": "Scion",
    "SEA": "SEAT",
    "SHE": "Shelby",
    "SPA": "Spania GTA",
    "SPY": "Spyker",
    "SSC": "SSC",
    "SUB": "Subaru",
    "SUZ": "Suzuki",
    "TOY": "Toyota",
    "TVR": "TVR",
    "ULT": "Ultima",
    "VAU": "Vauxhall",
    "VIP": "SRT",
    "VOL": "Volvo",
    "VW": "Volkswagen",
    "WIE": "Wiesmann",
}


def make_model(media: str, make: str | None = None) -> tuple[str, str]:
    """ "NIS_SkylineGTR_93" -> ("Nissan", "SkylineGTR"). Make comes from MAKES
    (the disc maker codes), falling back to `make` (a DLC pack's List_CarMake
    name via forza_roster.pack_info), else the media code."""
    parts = media.split("_")
    resolved = MAKES.get(parts[0].upper()) or make or parts[0]
    model = " ".join(p for p in parts[1:-1]) if len(parts) > 2 else (parts[1] if len(parts) > 1 else "")
    return resolved, model


def display_name(media: str, year: int | None, make: str | None = None) -> str:
    """ "NIS_SkylineGTR_93", 1993 -> "Nissan SkylineGTR (1993)"."""
    resolved, model = make_model(media, make=make)
    return f"{resolved} {model}".strip() + (f" ({year})" if year else "")


def _entry_make(entry: dict) -> tuple[str, str]:
    """(make, model) for a manifest car entry: recovers a pack-derived make from
    entry["name"] when the media code isn't in MAKES."""
    make, model = make_model(entry["media"])
    if entry["media"].split("_", 1)[0].upper() in MAKES:
        return make, model
    name = entry.get("name") or ""
    year = entry.get("year")
    if year and name.endswith(f" ({year})"):
        name = name[: -len(f" ({year})")]
    if model and name.endswith(f" {model}"):
        resolved = name[: -len(f" {model}")].strip()
        if resolved:
            return resolved, model
    return make, model


_PACK_INFO_MAKE_CACHE: dict[tuple[str, int, int], dict[str, str]] = {}


def _basename(path_str: str) -> str:
    """File name from a Windows or POSIX path string."""
    return path_str.replace("\\", "/").rsplit("/", 1)[-1] if path_str else ""


def _cached_dlc_make(cache: Path, media: str) -> str | None:
    """Look up a DLC car's List_CarMake display name from `<cache>/fm4/pack-info.json`."""
    disk_path = Path(cache) / "fm4" / "pack-info.json"
    try:
        st = disk_path.stat()
    except OSError:
        return None
    key = (os.path.normcase(str(disk_path.resolve())), st.st_size, st.st_mtime_ns)
    makes = _PACK_INFO_MAKE_CACHE.get(key)
    if makes is None:
        makes = {}
        with contextlib.suppress(OSError, ValueError):
            raw = json.loads(disk_path.read_text(encoding="utf-8"))
            entries = raw.get("entries") if isinstance(raw, dict) else None
            if isinstance(entries, dict):
                for entry in entries.values():
                    if not isinstance(entry, dict):
                        continue
                    for car_key, info in entry.items():
                        if isinstance(info, dict) and info.get("make"):
                            makes.setdefault(str(car_key).lower(), str(info["make"]))
        if len(_PACK_INFO_MAKE_CACHE) >= 4:
            _PACK_INFO_MAKE_CACHE.clear()
        _PACK_INFO_MAKE_CACHE[key] = makes
    return makes.get(media.lower())


def car_entry(
    media: str,
    year: int | None,
    games: str,
    source: Source,
    cache: Path,
    spool_id: int,
    host: int,
    host_name: str,
    report: dict,
    *,
    isos: list[Path] | None = None,
    make: str | None = None,
) -> dict:
    """One car's record in the manifest's "cars" (port_car and port_batch)."""
    if make is None and media.split("_", 1)[0].upper() not in MAKES and source.dlc:
        from dsfforza.build import fm4_dlc

        if fm4_dlc.enabled():
            make = fm4_dlc.source_make(source, media, cache=cache, isos=isos)
        if make is None:
            make = _cached_dlc_make(cache, media)
    return {
        "media": media,
        "name": display_name(media, year, make=make),
        "year": year,
        "game": source.game,
        "games_available": games,
        "source": {
            "iso": _basename(source.iso),
            "where": source.where,
            # a DLC package by its file name, like the disc image (any folder under assets/)
            "package": _basename(source.package) if source.dlc else source.package,
            "path": source.path,
        },
        "cache": str(Path(cache) / source.game.lower() / media),
        "spool_id": spool_id,
        "interior_id": spool_id + 1000,
        "exterior_id": spool_id + 2000,
        "host": host,
        "host_name": host_name,
        **report,
    }


# --- finding and extracting cars --------------------------------------------------


@dataclass
class CarRequest:
    media: str
    game: str | None  # "FH1", "FM4" or None (prefer FH1)


def parse_car(text: str) -> CarRequest:
    name, _, game = text.partition("@")
    if game and game.lower() not in ("fh1", "fm4"):
        raise SystemExit(f"--car {text}: suffix must be @fh1 or @fm4")
    return CarRequest(name, game.upper() or None)


def pick_source(cars: dict, request: CarRequest):
    car = cars.get(request.media.lower())
    if car is None or car.kind != "car":
        raise SystemExit(f"{request.media}: not a car on the discs (see research/forza-roster.tsv)")
    sources = [s for s in car.sources if s.kind == "car"]
    if request.game:
        sources = [s for s in sources if s.game == request.game]
    if not sources:
        raise SystemExit(f"{request.media}: not on the {request.game} discs (only {car.games})")
    # Prefer player-selectable sources over non-selectable AI-traffic stubs when both exist
    # (Data_Car IsDrivable/IsSelectable: research/forza-sources.md, "FH1 AI-traffic stubs").
    # Single-source traffic cars and explicit @fh1 requests still fall through to `sources`.
    playable = [s for s in sources if s.playable]
    if playable:
        sources = playable
    if len(sources) > 1 and any(s.dlc for s in sources):
        # A DLC car also on a disc: the version by its files (forza_roster.choose_source).
        # Playable disc overlaps keep GAME_PREFERENCE: 9 FM4 disc cars lack ShaderSettings.xml.
        wanted = [w.format(name=car.name).lower() for w in WANTED]
        return car, choose_source(sources, wanted, GAME_PREFERENCE)[0]
    for game in [request.game] if request.game else GAME_PREFERENCE:
        for source in sources:
            if source.game == game:
                return car, source
    raise SystemExit(f"{request.media}: not on the {request.game} discs (only {car.games})")


_SHARED_ZIP_STACK: list[list] = []


def _has_live_source(source: Source) -> bool:
    """True when `source`'s backing disc image or DLC package file exists on disk."""
    iso = getattr(source, "iso", "")
    if iso:
        return Path(iso).is_file()
    package = getattr(source, "package", "")
    if package:
        return Path(package).is_file()
    return False


def _cached_main_carbin(folder: Path, media: str) -> Path | None:
    """Return the main carbin in `folder` if already extracted on disk, else None."""
    if not folder.is_dir():
        return None
    try:
        files = [p for p in folder.iterdir() if p.is_file()]
    except OSError:
        return None
    target = f"{media}.carbin".lower()
    for p in files:
        if p.name.lower() == target:
            return p
    if classify(media, [p.name for p in files]) == "car":
        for p in files:
            low = p.name.lower()
            if (
                low.endswith(".carbin")
                and not low.startswith("stripped_")
                and "_" in low
                and not any(t in low for t in ("_lod0", "_cockpit", "caliper", "rotor"))
            ):
                return p
    return None


def _open_car_zip_raw(source: Source) -> tuple[XIso | BinaryIO, ForzaZip, str]:
    if source.package:
        if not _has_live_source(source):
            raise FileNotFoundError(f"source image/package not found: {source.iso or source.package}")
        handle, package = open_package(source)
        inner, folder = source.path.split("::", 1)
        return handle, ForzaZip(package.open(inner)), folder.lower()
    if not source.iso or not Path(source.iso).is_file():
        raise FileNotFoundError(f"Forza disc image not found: {source.iso or source.path or source.where}")
    image = XIso(source.iso)
    return image, ForzaZip(image.open(image.find(source.path))), ""


def open_car_zip(source: Source) -> tuple[XIso | BinaryIO, ForzaZip, str]:
    """(handle to close, zip, folder prefix inside the zip) for a roster source: a car zip
    on a disc, or a car folder in a pack (on disc 2, or a DLC package file)."""
    if _SHARED_ZIP_STACK and _SHARED_ZIP_STACK[-1][0] == source:
        slot = _SHARED_ZIP_STACK[-1]
        if slot[1] is None:
            slot[1] = _open_car_zip_raw(source)
        _, archive, prefix = slot[1]
        return _BorrowedHandle(), archive, prefix  # type: ignore[return-value]
    return _open_car_zip_raw(source)


def _factory_bases(gamedb: Path | None, media: str) -> list[str]:
    """Distinct XDS stems in factory order. The first row supplies palette slot zero (#1209)."""
    if gamedb is None:
        return []
    try:
        with contextlib.closing(sqlite3.connect(gamedb.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute(
                "SELECT c.BaseTexture FROM Data_Car d JOIN Combo_Colors c ON c.Ordinal = d.Id "
                "WHERE d.MediaName = ? COLLATE NOCASE ORDER BY c.Sequence",
                (media,),
            ).fetchall()
    except sqlite3.Error:
        return []
    return list(dict.fromkeys(Path((name or "").strip()).stem.lower() or "nodamage" for (name,) in rows))


def colour_variants(names: set[str], written: set[str], preferred: str | None = None) -> dict[str, str]:
    """Map canonical files to the first finish's zip members (lower case).

    Without a matching main sheet keep plain, then the first sorted variant.
    Keep plain LOD0 only when the chosen sheet has no cockpit counterpart.
    """
    if preferred and f"{preferred}.xds" in names:
        stem = preferred
    elif "nodamage.xds" in written:
        return {}
    else:
        variants = (
            n.removesuffix(".xds")
            for n in names
            if n.startswith("nodamage") and n.endswith(".xds") and "/" not in n and not n.endswith("_lod0.xds")
        )
        stem = min(variants, default=None)
    if not stem or stem == "nodamage":
        return {}
    out = {"nodamage.xds": f"{stem}.xds"}
    if f"{stem}_lod0.xds" in names:
        out["nodamage_lod0.xds"] = f"{stem}_lod0.xds"
    return out


def car_folder(cache: Path, game: str, media: str) -> Path:
    """cache/<game>/<media>/: where extract_car puts a car's files."""
    return cache / game.lower() / media


# Canonical names are consumed by all atlas readers. Keep the original ZIP
# members separately so selecting a named finish cannot destroy the plain pair.
_BASE_DIR = "base_textures"
_BASE_PAIR = ("nodamage.xds", "nodamage_lod0.xds")


def _cached_sheets(folder: Path, bound: dict) -> tuple[dict[str, Path], dict[str, Path]]:
    """Index originals by member name. A canonical file may itself be a named
    variant, so only count it as plain if the old stamp says so."""
    originals = folder / _BASE_DIR
    files = {p.name.lower(): p for p in folder.iterdir() if p.name.lower().startswith("nodamage") and p.is_file()}
    sheets = {name: path for name, path in files.items() if name not in _BASE_PAIR}
    if originals.is_dir():
        sheets.update({p.name.lower(): p for p in originals.iterdir() if p.is_file()})
    for key in _BASE_PAIR:
        if key in files and isinstance(current := bound.get(key, key), str):
            sheets.setdefault(current, files[key])
    return files, sheets


def _bind_cached_base(folder: Path, preferred: str, stamp: dict) -> None:
    """Use a cached factory pair without opening the source. Legacy caches may have
    only canonical files, or have loose named sheets alongside them."""
    bound = stamp.get("variants", {})
    if not isinstance(bound, dict):
        return
    files, sheets = _cached_sheets(folder, bound)
    if f"{preferred}.xds" not in sheets:
        return
    variants = colour_variants(set(sheets), set(sheets), preferred)
    changed = False
    for key in _BASE_PAIR:
        member = variants.get(key, key)
        target = files.get(key, folder / key)
        current = bound.get(key, key)
        if member not in sheets or (member == current and key in files):
            continue
        # Preserve the only copy before replacing a legacy canonical file.
        if isinstance(current, str) and sheets.get(current) == target and re.fullmatch(r"nodamage\w*\.xds", current):
            _fs.write_atomic(folder / _BASE_DIR / current, target.read_bytes())
        _fs.write_atomic(target, sheets[member].read_bytes())
        changed = True
    if not changed:
        return
    # A cache-only rebind does not certify that all ZIP members were extracted.
    stamp.update(variants=variants, default_base=preferred)
    stamp.pop("factory_bases", None)
    _fs.write_atomic(folder / "source.json", json.dumps(stamp, indent=1))


def _write_car_files(
    folder: Path,
    archive: ForzaZip,
    prefix: str,
    infos: dict,
    wanted: set[str],
    variants: dict[str, str],
    bases: list[str],
) -> list[str]:
    """Read each ZIP member once, even when it also supplies a canonical file."""
    targets = {}
    for key in sorted((wanted & infos.keys()) | variants.keys()):
        # Keep the ZIP spelling of the plain member on case-sensitive caches.
        relative = infos[key].filename.replace("\\", "/")[len(prefix) :] if key in infos else key
        targets.setdefault(variants.get(key, key), []).append(relative)
    for stem in bases:
        for name in (f"{stem}.xds", f"{stem}_lod0.xds"):
            if name in infos:
                targets.setdefault(name, []).append(f"{_BASE_DIR}/{name}")
    written = []
    for member, paths in targets.items():
        data = archive.read(infos[member])
        for relative in paths:
            # Never stamp a changed sheet if a locked file couldn't be replaced.
            _fs.write_atomic(folder / relative, data, keep_if_locked=not member.startswith("nodamage"))
            written.append(relative)
    return written


def _car_cache_hit(folder: Path, old: dict, source: Source, preferred: str, bases: list[str]) -> bool:
    # Record requested stems separately from actual members: missing LOD0
    # (RAV4 silvertrim) must not cause an extraction on every build.
    files = old.get("files", [])
    return (
        old.get("path") == source.path
        and old.get("wanted") == list(WANTED)
        and old.get("default_base", "nodamage") == preferred
        and old.get("factory_bases", []) == bases
        and ("variants" in old or "nodamage.xds" in {f.lower() for f in files})
        and all((folder / f).is_file() for f in files if f.lower() in _BASE_PAIR or f.startswith(f"{_BASE_DIR}/"))
    )


def extract_car(
    source: Source, media: str, cache: Path, log=print, *, cache_only: bool = False, gamedb: Path | None = None
) -> Path:
    """Extract the files the conversion needs into cache/<game>/<media>/."""
    folder = car_folder(cache, source.game, media)
    stamp = folder / "source.json"
    old = _fs.read_json(stamp, {})
    if not isinstance(old, dict):
        old = {}
    ordered = _factory_bases(gamedb, media)
    preferred = ordered[0] if ordered else "nodamage"
    # Single-base cars already have their only pair under the canonical names.
    bases = ordered if len(ordered) > 1 else []
    if cache_only:
        if _cached_main_carbin(folder, media) is not None:
            if ordered:
                _bind_cached_base(folder, preferred, old)
            return folder
        raise SystemExit(
            f"{media}: missing cached carbin ({folder / f'{media}.carbin'}) in cache-only mode; "
            "extract from Forza disc images (assets/*.iso or --iso)"
        )
    if _car_cache_hit(folder, old, source, preferred, bases):
        return folder
    try:
        image, archive, prefix = open_car_zip(source)
    except FileNotFoundError:
        if _cached_main_carbin(folder, media) is not None:
            if ordered:
                _bind_cached_base(folder, preferred, old)
            return folder
        raise SystemExit(
            f"{media}: missing cached carbin ({folder / f'{media}.carbin'}) and source image/package not found "
            f"({source.iso or source.package or source.where}); extract from Forza disc images (assets/*.iso or --iso)"
        ) from None
    try:
        wanted = {w.format(name=media).lower() for w in WANTED}
        infos = {}
        for info in archive.entries():
            name = info.filename.replace("\\", "/")
            if not info.is_dir() and name.lower().startswith(prefix):
                infos[name[len(prefix) :].lower()] = info
        variants = colour_variants(set(infos), wanted & infos.keys(), preferred)
        written = _write_car_files(folder, archive, prefix, infos, wanted, variants, bases)
    finally:
        image.close()
    if f"{media}.carbin".lower() not in {w.lower() for w in written}:
        raise SystemExit(f"{media}: no main carbin in {source.path}")
    _fs.write_atomic(
        stamp,
        json.dumps(
            {
                "game": source.game,
                "where": source.where,
                "iso": source.iso,
                "package": source.package,
                "path": source.path,
                "files": sorted(written),
                "wanted": list(WANTED),
                "default_base": preferred,
                "factory_bases": bases,
                "variants": variants,
            },
            indent=1,
        ).encode(),
    )
    log(f"{media}: extracted {len(written)} files from {source.where} to {folder}")
    for canonical, variant in variants.items():
        log(f"{media}: using {variant} for {canonical}")
    return folder


# The car's wheel texture (forza_materials.WHEEL): both FH1 (default.xex 0x82009a10 /
# 0x8200b110) and FM4 (default.xex 0x8200afb0 / 0x8200c598) resolve a car's stock wheel
# archive via `Data_Car.StockWheelID = List_Wheels.Id` -> `List_Wheels.MediaName`, then open
# `media/wheels/<WheelMediaName>.zip` on the discs or `media/wheels/<WheelMediaName>/` in the
# car's disc 2 / DLC pack (all 851 car sources resolve inside their own disc or pack; 52 race
# and Showcase variants share another car's wheel archive: research/forza-sources.md,
# "Stock wheel archives"). It holds the wheel carbin (the main carbin's wheel section plus
# LOD 0), wheel.xds (what the rim techniques sample at LOD 1+), wheel_LOD0.xds and the blur
# discs wheel0..3.xds.
# The archive's carbin ({name}.carbin) is cached as wheel.carbin (the main carbin has
# the car's name too): forza2dsf.load_car takes its wheel when the main carbin has none.
# wheel2.xds, the middle blur picture, is the wheel's speed-blur disc (fm.WHEEL_BLUR).
# The wheel's shader settings (forza_materials.wheel_shader_settings: Forza reads the wheel
# archive's own ShaderSettings.xml for a wheel, not the car's; #424), under a name of its own
# beside the car's ShaderSettings.xml.
WHEEL_FILES = ("wheel.xds", "{name}.carbin", "wheel2.xds", "ShaderSettings.xml")
WHEEL_RENAME = {"{name}.carbin": forza2dsf.WHEEL_CARBIN, "ShaderSettings.xml": fm.WHEEL_SETTINGS_FILE}
WHEEL_STAMP = "wheel_source.json"
_WHEEL_TARGETS = frozenset(WHEEL_RENAME.get(w, w).lower() for w in WHEEL_FILES)
_STOCK_WHEELS_CACHE: dict[tuple[str, int, int], dict[str, str]] = {}


def stock_wheel_media(gamedb: Path | None, media: str) -> str | None:
    """Resolve `Data_Car.StockWheelID -> List_Wheels.MediaName` for `media` from `gamedb`.

    Cached per `(resolved_path, size, mtime_ns)`. Returns None if `gamedb` is absent,
    unreadable, lacks Data_Car/List_Wheels, or has no row for `media`.
    """
    if gamedb is None:
        return None
    path = Path(gamedb)
    try:
        st = path.stat()
    except OSError:
        return None
    resolved = path.resolve()
    key = (os.path.normcase(str(resolved)), st.st_size, st.st_mtime_ns)
    mapping = _STOCK_WHEELS_CACHE.get(key)
    if mapping is None:
        try:
            db = sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True)
            try:
                mapping = read_stock_wheels(db)
            finally:
                db.close()
        except sqlite3.DatabaseError:
            return None
        if len(_STOCK_WHEELS_CACHE) >= 8:
            _STOCK_WHEELS_CACHE.clear()
        _STOCK_WHEELS_CACHE[key] = mapping
    return mapping.get(media.lower())


def wheel_source(source: Source, media: str) -> tuple[str, str]:
    """(zip path on the disc or in the package, folder prefix inside it) of a car's
    wheel archive: media/cars/X.zip -> media/wheels/X.zip; pack cars
    (<inner zip>::media/cars/x/) -> (<inner zip>, media/wheels/x/)."""
    if source.package:
        inner = source.path.split("::", 1)[0]
        return inner, f"media/wheels/{media}/".lower()
    base = source.path.replace("\\", "/").rsplit("/", 2)[0]  # "media" or "Media"
    return f"{base}/wheels/{media}.zip", ""


def _extract_stamped(
    folder: Path,
    stamp_name: str,
    expected: dict,
    open_archive,
    match_entry,
    *,
    check_files: bool = False,
    cache_only: bool = False,
    fallback_files=None,
) -> tuple[bool, list[str]]:
    """Shared stamp-checked extraction from a Forza zip into `folder`.

    `open_archive()` returns `(handle_to_close, archive_or_None, prefix)`;
    `match_entry(relative_path, written)` returns `(target_path, record_name)` or None.
    Returns `(from_cache, files)`.
    """
    stamp = folder / stamp_name
    try:
        old = json.loads(stamp.read_text())
    except (OSError, ValueError):
        old = {}
    if all(old.get(k) == v for k, v in expected.items()) and (
        not check_files or all((folder / name).is_file() for name in old.get("files", ()))
    ):
        return True, old.get("files", [])
    if cache_only:
        return True, (fallback_files() if fallback_files is not None else [])
    try:
        handle, archive, prefix = open_archive()
    except FileNotFoundError:
        if fallback_files is not None:
            return True, fallback_files()
        raise
    written: list[str] = []
    try:
        for info in archive.entries() if archive is not None else []:
            name = info.filename.replace("\\", "/")
            if info.is_dir() or not name.lower().startswith(prefix):
                continue
            hit = match_entry(name[len(prefix) :], written)
            if hit is None:
                continue
            target, record = hit
            target.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(target, archive.read(info))
            written.append(record)
    finally:
        handle.close()
    folder.mkdir(parents=True, exist_ok=True)
    write_atomic(stamp, json.dumps({**expected, "files": sorted(written)}, indent=1).encode())
    return False, written


def extract_animation(
    source: Source, folder: Path, log=print, *, cache_only: bool = False
) -> forza_animation.Source | None:
    """Optional stock wing/headlight data. Keep this out of the WANTED source-selection vote."""
    from dsfforza.convert.damage.host import headlight_articulated, wing_articulated

    if not (wing_articulated(folder) or headlight_articulated(folder)):
        return None
    # Read the declaration from the same ZIP too. A cached CarAttribs.xml can
    # outlive a change to a package without that member. Never consume a file
    # left on disk by the previous source unless this extraction lists it.
    members = ("carattribs.xml", "caranimationevents.xml", "car_skeleton_lod05.gr2", "car_animations_lod05.gr2")
    expected = {
        "game": source.game,
        "iso": source.iso,
        "package": source.package,
        "path": source.path,
        "wanted": list(members),
    }
    dest = folder / "animation"

    def match(rel, written):
        name = rel.lower()
        return (dest / name, name) if name in members and name not in written else None

    _, files = _extract_stamped(
        dest,
        "source.json",
        expected,
        lambda: open_car_zip(source),
        match,
        check_files=True,
        cache_only=cache_only,
        fallback_files=lambda: [m for m in members if (dest / m).is_file()],
    )
    if set(files) != set(members):
        return None
    blobs = [(dest / name).read_bytes() for name in members]
    try:
        return forza_animation.read(*blobs)
    except (ET.ParseError, KeyError, ValueError, struct.error) as exc:
        # Missing XML attributes, malformed XML or unsupported/truncated GR2.
        log(f"Skipping optional wing animation for {folder.name}: {exc}")
        return None


def _wheel_candidates(source: Source, media: str, gamedb: Path | None) -> list[tuple[str, str, str]]:
    """Ordered `(wheel_media, archive_path, prefix)` candidates for `media`.

    Uses `Data_Car.StockWheelID -> List_Wheels.MediaName` first (matching FH1/FM4
    `default.xex`), keeping `media` directly when the names match case-insensitively so
    existing cache stamps stay valid, and falling back to `media` if the resolved archive
    is missing from `source`.
    """
    resolved = stock_wheel_media(gamedb, media)
    if resolved and resolved.lower() != media.lower():
        return [(resolved, *wheel_source(source, resolved)), (media, *wheel_source(source, media))]
    return [(media, *wheel_source(source, media))]


def _read_wheel_stamp(stamp: Path) -> dict:
    try:
        data = json.loads(stamp.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _wheel_stamp_hit(old: dict, candidates: list[tuple[str, str, str]]) -> list[str] | None:
    """Return cached wheel file list when `old` matches `candidates`, else None."""
    if old.get("wanted") != list(WHEEL_FILES):
        return None
    _, p_path, p_prefix = candidates[0]
    if len(candidates) == 1:
        if old.get("path") == p_path and old.get("prefix") == p_prefix and "stock" not in old:
            return list(old.get("files", []))
        return None
    _, f_path, f_prefix = candidates[1]
    if old.get("path") == p_path and old.get("prefix") == p_prefix:
        files = list(old.get("files", []))
        if files or old.get("fallback") == [f_path, f_prefix]:
            return files
    if old.get("path") == f_path and old.get("prefix") == f_prefix and old.get("stock") == [p_path, p_prefix]:
        return list(old.get("files", []))
    return None


def _extract_wheel_candidate(source: Source, folder: Path, wheel_media: str, path: str, prefix: str) -> list[str]:
    """Extract `WHEEL_FILES` for `wheel_media` from `(path, prefix)` inside `source`."""
    wanted = {w.format(name=wheel_media).lower(): WHEEL_RENAME.get(w, w).lower() for w in WHEEL_FILES}
    if source.package:
        if not _has_live_source(source):
            raise FileNotFoundError(f"source image/package not found: {source.iso or source.package}")
        handle, package = open_package(source)
        try:
            archive = ForzaZip(package.open(path))
        except Exception:
            handle.close()
            raise
    else:
        if not source.iso or not Path(source.iso).is_file():
            raise FileNotFoundError(f"Forza disc image not found: {source.iso or source.where}")
        handle = XIso(source.iso)
        try:
            archive = ForzaZip(handle.open(handle.find(path)))
        except KeyError:
            archive = None
        except Exception:
            handle.close()
            raise
    written: list[str] = []
    try:
        for info in archive.entries() if archive is not None else []:
            name = info.filename.replace("\\", "/")
            if info.is_dir() or not name.lower().startswith(prefix):
                continue
            target = wanted.get(name[len(prefix) :].lower())
            if target is None:
                continue
            dest = folder / target
            dest.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(dest, archive.read(info))
            written.append(target)
    finally:
        handle.close()
    return sorted(written)


def _cached_wheel_files(folder: Path) -> list[str]:
    """Wheel files already present in `folder` when no ISO/package is available."""
    return sorted(name for name in _WHEEL_TARGETS if (folder / name).is_file())


def extract_wheel(
    source: Source,
    media: str,
    cache: Path,
    log=print,
    *,
    gamedb: Path | None = None,
    cache_only: bool = False,
) -> list[str]:
    """Put the car's wheel texture (WHEEL_FILES) into its cache folder, beside the
    car files; its own stamp, so caches made before stay valid. Resolves
    `Data_Car.StockWheelID -> List_Wheels.MediaName` from `gamedb` (falling back to
    `media` if the resolved archive is absent). Returns the files written (cached: the
    stamp's list; none if the car has no wheel archive)."""
    folder = cache / source.game.lower() / media
    candidates = _wheel_candidates(source, media, gamedb)
    stamp = folder / WHEEL_STAMP
    old = _read_wheel_stamp(stamp)
    hit = _wheel_stamp_hit(old, candidates)
    if hit is not None:
        return hit
    if cache_only:
        return _cached_wheel_files(folder)

    p_media, p_path, p_prefix = candidates[0]
    try:
        written = _extract_wheel_candidate(source, folder, p_media, p_path, p_prefix)
    except FileNotFoundError:
        return _cached_wheel_files(folder)
    chosen_path, chosen_prefix = p_path, p_prefix
    extra: dict = {}
    if not written and len(candidates) > 1:
        f_media, f_path, f_prefix = candidates[1]
        written = _extract_wheel_candidate(source, folder, f_media, f_path, f_prefix)
        if written:
            chosen_path, chosen_prefix = f_path, f_prefix
            extra["stock"] = [p_path, p_prefix]
        else:
            extra["fallback"] = [f_path, f_prefix]

    kept = {w.lower() for w in written}
    for stale in old.get("files", ()):
        if isinstance(stale, str) and stale.lower() in _WHEEL_TARGETS and stale.lower() not in kept:
            (folder / stale).unlink(missing_ok=True)

    folder.mkdir(parents=True, exist_ok=True)
    record = {"path": chosen_path, "prefix": chosen_prefix, **extra, "wanted": list(WHEEL_FILES), "files": written}
    write_atomic(stamp, json.dumps(record, indent=1).encode())
    log(
        f"{media}: wheel texture {', '.join(written) if written else 'not found'} "
        f"({chosen_path}{'::' + chosen_prefix if chosen_prefix else ''})"
    )
    return written


# The car's brake rotors (forza2dsf.brake_rotor_section): <car>_rotorLF_LOD0.carbin and
# _rotorLR_ (front and rear axle; the right-hand ones mirror them) in the car's zip, LOD 0
# only. Cached under the names in BRAKE_FILES (some zips name the carbins differently from
# the zip), with their own stamp so caches made before stay valid.
BRAKE_FILES = {"rotorlf": forza2dsf.ROTOR_CARBINS["front"], "rotorlr": forza2dsf.ROTOR_CARBINS["rear"]}
BRAKE_FILES.update({"caliper" + key.lower(): file for key, file in calipers.FILES.items()})
BRAKE_STAMP = "brake_source.json"


def extract_brakes(source: Source, media: str, cache: Path, log=print, *, cache_only: bool = False) -> list[str]:
    """Put the car's front and rear brake rotor and caliper carbins (BRAKE_FILES) into its cache folder.
    Returns the files written (cached: the stamp's list; none if the car has no brake parts)."""
    folder = cache / source.game.lower() / media

    def match(rel: str, written: list[str]):
        low = rel.lower()
        m = re.fullmatch(r".*_((?:rotor|caliper)[lr][fr])_lod0\.carbin", low)
        if m is None or "/" in rel or low.startswith("stripped_"):
            return None
        target = BRAKE_FILES.get(m.group(1))
        return (folder / target, target) if target is not None and target not in written else None

    cached, written = _extract_stamped(
        folder,
        BRAKE_STAMP,
        {"path": source.path, "wanted": sorted(BRAKE_FILES.values())},
        lambda: open_car_zip(source),
        match,
        cache_only=cache_only,
        fallback_files=lambda: sorted(target for target in BRAKE_FILES.values() if (folder / target).is_file()),
    )
    if not cached:
        log(f"{media}: brake parts {', '.join(sorted(written)) if written else 'not found'}")
    return written


# The car's per-colour paint settings (paint.colour_settings): ColorShaderSettings<N>.xml in
# the car's folder of its zip, N = Combo_Colors.Sequence (64 roster cars have them). Their own
# stamp, so caches made before stay valid.
COLOUR_SETTINGS = re.compile(r"colorshadersettings\d+\.xml")
COLOUR_SETTINGS_STAMP = "colour_settings_source.json"


def extract_colour_settings(
    source: Source, media: str, cache: Path, log=print, *, cache_only: bool = False
) -> list[str]:
    """Put the car's ColorShaderSettings<N>.xml into its cache folder. Returns the files
    written (cached: the stamp's list; none for most cars)."""
    folder = cache / source.game.lower() / media

    def match(rel: str, _written: list[str]):
        return (folder / rel, rel) if COLOUR_SETTINGS.fullmatch(rel.lower()) else None

    cached, written = _extract_stamped(
        folder,
        COLOUR_SETTINGS_STAMP,
        {"path": source.path, "wanted": COLOUR_SETTINGS.pattern},
        lambda: open_car_zip(source),
        match,
        cache_only=cache_only,
        fallback_files=lambda: (
            sorted(p.name for p in folder.iterdir() if p.is_file() and COLOUR_SETTINGS.fullmatch(p.name.lower()))
            if folder.is_dir()
            else []
        ),
    )
    if not cached and written:
        log(f"{media}: colour settings {', '.join(sorted(written))}")
    return written


DASH_STAMP = "dash_source.json"
DASH_FOLDER = "digitalgauge"  # the car's Anark dash scene (cockpit digital displays)
DASH_MEDIA = "dash_media"  # per game: shared dashboard textures and the vector fonts
DASH_MEDIA_ZIPS = (  # (zip on the disc, member prefix, folder under DASH_MEDIA)
    ("media/cars/shared.zip", "dashboards/", "shared/dashboards"),
    ("media/ui/fonts.zip", "", "fonts"),
)


def extract_dash(source: Source, media: str, cache: Path, log=print, *, cache_only: bool = False) -> list[str]:
    """The car's DigitalGauge/ folder (Dash_<car>.bsg/.fbf/.bgf and its textures:
    formats/anark.py) into <cache folder>/digitalgauge/; its own stamp, so caches made
    before stay valid. Returns the files (none if the car has no dash scene)."""
    folder = cache / source.game.lower() / media

    def match(rel: str, _written: list[str]):
        if not rel.lower().startswith("digitalgauge/"):
            return None
        name = rel.rsplit("/", 1)[-1]
        return folder / DASH_FOLDER / name, name

    dash_dir = folder / DASH_FOLDER
    cached, written = _extract_stamped(
        folder,
        DASH_STAMP,
        {"path": source.path},
        lambda: open_car_zip(source),
        match,
        cache_only=cache_only,
        fallback_files=lambda: sorted(p.name for p in dash_dir.iterdir() if p.is_file()) if dash_dir.is_dir() else [],
    )
    if not cached and written:
        log(f"{media}: dash scene, {len(written)} files")
    return written


WOOD_STAMP = "wood_source.json"


def _cockpit_has_wood(folder: Path, media: str) -> bool:
    """True when `<media>_cockpit.carbin` exists in `folder` and carries a non-empty `wood` subsection."""
    from dsfforza.formats import carbin

    sections = cockpit.load_cockpit(folder, media)
    if not sections:
        return False
    return any(
        "wood" in sub.material.lower() and len(carbin.sub_tri_array(sub))
        for section in sections
        for sub in section.subsections
    )


def _unlink_stale_wood(folder: Path) -> None:
    if not folder.is_dir():
        return
    for p in list(folder.iterdir()):
        if p.name.lower() == "wood.xds":
            p.unlink(missing_ok=True)


def extract_wood(source: Source, media: str, folder: Path, log=print, *, cache_only: bool = False) -> list[str]:
    """Extract `wood.xds` (CockpitWoodSampler, Shared.zip textures.xml) on demand whenever
    `<media>_cockpit.carbin` contains a `wood` subsection. Uses its own stamp (`wood_source.json`)
    so older caches need no roster-wide invalidation, and clears stale `wood.xds` when a changed
    source lacks it."""
    pkg_id = Path(source.package).name if source.package else ""
    expected = {"game": source.game, "package": pkg_id, "path": source.path}
    stamp = folder / WOOD_STAMP
    if not _cockpit_has_wood(folder, media):
        if not cache_only and stamp.is_file():
            try:
                old = json.loads(stamp.read_text())
            except (OSError, ValueError):
                old = {}
            if not all(old.get(k) == v for k, v in expected.items()):
                _unlink_stale_wood(folder)
                stamp.unlink(missing_ok=True)
        return []
    cached, written = _extract_stamped(
        folder,
        WOOD_STAMP,
        expected,
        lambda: open_car_zip(source),
        lambda rel, w: (folder / "wood.xds", "wood.xds") if rel.lower() == "wood.xds" and "wood.xds" not in w else None,
        check_files=True,
        cache_only=cache_only,
        fallback_files=lambda: ["wood.xds"] if (folder / "wood.xds").is_file() else [],
    )
    if not cached and not written:
        _unlink_stale_wood(folder)
    if not cached:
        log(f"{media}: wood texture {', '.join(written) if written else 'not found'}")
    return written


def extract_trim_media(isos: list[Path], game: str, cache: Path) -> Path | None:
    """Race textures and settings have their own cache, independent of car and dash stamps."""
    from dsfforza.build.forza_roster import discs_of
    from dsfforza.convert import trims

    target = cache / game.lower() / trims.FOLDER
    missing = {name for name in trims.INPUTS if not (target / name).is_file()}
    if not missing:
        return target
    if not isos:
        return None
    for iso in discs_of(isos, game):
        image = XIso(iso)
        try:
            try:
                entry = image.find("Media/cars/Shared.zip")
            except KeyError:
                continue
            archive = ForzaZip(image.open(entry))
            for member in archive.entries():
                name = member.filename.lower().replace("\\", "/")
                if name in missing:
                    path = target / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    write_atomic(path, archive.read(member))
                    missing.remove(name)
            if not missing:
                return target
        finally:
            image.close()
    return None


def extract_dash_media(isos: list[Path], game: str, cache: Path) -> Path | None:
    """The game's shared dashboard textures (Media/cars/Shared.zip dashboards/) and
    vector fonts (Media/UI/Fonts.zip) under <cache>/<game>/dash_media/, from the first
    disc of that game that has them."""
    target = cache / game.lower() / DASH_MEDIA
    if (target / "done").exists():
        return target
    from dsfforza.build.forza_roster import discs_of

    found = set()
    for iso in discs_of(isos, game):  # by default.xex, disc 1 first
        image = XIso(iso)
        try:
            for path, member, sub in DASH_MEDIA_ZIPS:
                if path in found:
                    continue
                try:
                    archive = ForzaZip(image.open(image.find(path)))
                except KeyError:
                    continue
                for info in archive.entries():
                    name = info.filename.replace("\\", "/")
                    if info.is_dir() or not name.lower().startswith(member):
                        continue
                    out = target / sub / name[len(member) :]
                    out.parent.mkdir(parents=True, exist_ok=True)
                    write_atomic(out, archive.read(info))
                found.add(path)
        finally:
            image.close()
    if not found:
        return None
    write_atomic(target / "done", json.dumps(sorted(found)).encode())
    return target


def extract_gamedb(isos: list[Path], game: str, cache: Path, *, db_dir: Path | None = None) -> Path | None:
    """The game's Media/db/gamedb.slt, from the first disc of that game that has it (or
    from `out/db/` when `isos` is empty in cache-only mode)."""
    target = cache / game.lower() / "gamedb.slt"
    if target.exists():
        return target
    from dsfforza.build.forza_roster import discs_of

    for iso in discs_of(isos, game):  # by default.xex, whatever the files are called
        image = XIso(iso)
        try:
            try:
                entry = image.find("Media/db/gamedb.slt")
            except KeyError:
                continue
            # Under a temporary name: a cut-short copy must not pass for the database later.
            temp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
            try:
                image.extract(entry, temp)
                Path(temp).replace(target)
            except PermissionError:  # another process has it open, so it is already there
                if not target.exists():
                    raise
            finally:
                temp.unlink(missing_ok=True)
            return target
        finally:
            image.close()
    if not isos or db_dir is not None:
        return cached_gamedb(game, cache, db_dir=db_dir, dlc=False)
    return None


# --- building ---------------------------------------------------------------------


def uid_prefix(*parts) -> bytes:
    return hashlib.sha1(":".join(str(p) for p in parts).encode()).digest()[:4]


def vanilla_limits(stream, entries, mdxn_limit: int | None = None) -> tuple[dict[int, int], dict[int, int]]:
    """(NONR buffer per kind from the SSLP header, largest vanilla MDXN per kind, or
    mdxn_limit (--mdxn-limit) where that is bigger)."""
    nonr = child(next(e for e in entries if e.tag == "SSIC"), "NONR")
    header = clone_vehicle.read_leaf(stream, child(nonr, "SSLP"))
    nonr_limit = dict(enumerate(struct.unpack_from("<3I", header, 8)))
    mdxn_max: dict[int, int] = {}
    for _, index, kind in clone_vehicle.sslp_records(stream, entries):
        mdxn = next((c for c in entries[index].children if c.tag == "MDXN"), None)
        if mdxn is not None:
            mdxn_max[kind] = max(mdxn_max.get(kind, 0), mdxn.size)
    if mdxn_limit:
        # MDXN and the final sector-rounded vehicle read are separate checks.
        mdxn_max = {kind: max(size, mdxn_limit) for kind, size in mdxn_max.items()}
    return nonr_limit, mdxn_max


def read_capacity(args) -> int:
    return vehicle_spool.PLUGIN_READ_BUFFER if getattr(args, "vehicle_buffer", False) else STATIC_READ_BUFFER


def primary_atlas_size(read_limit: int, mdxn_max: dict[int, int]) -> tuple[int, int] | None:
    """Keep the host atlas dimensions for stock and explicitly constrained conversions."""
    if read_limit == vehicle_spool.PLUGIN_READ_BUFFER and min(mdxn_max[0], mdxn_max[1]) >= read_limit:
        return HD_ATLAS_SIZE
    return None


def build_limits(stream, entries, args):
    limit = args.mdxn_limit
    if limit is None and getattr(args, "vehicle_buffer", False):
        limit = read_capacity(args)
    return vanilla_limits(stream, entries, limit)


def check_entry(
    vehc, kind: int, nonr_limit: dict, mdxn_max: dict, read_limit: int = STATIC_READ_BUFFER
) -> tuple[dict, list[str]]:
    sizes = {c.tag: entry_size(c) for c in vehc.children}
    total = layout(vehc.children)[0]
    read = vehicle_spool.read_size(vehc, total)
    problems = []
    if sizes.get("NONR", 0) > nonr_limit[kind]:
        problems.append(f"NONR {sizes['NONR']:#x} > SSLP buffer {nonr_limit[kind]:#x}")
    if sizes.get("MDXN", 0) > mdxn_max[kind]:
        problems.append(f"MDXN {sizes['MDXN']:#x} > limit {mdxn_max[kind]:#x}")
    if read > read_limit:
        problems.append(f"VEHC read size {read:#x} > buffer {read_limit:#x}")
    for mdxn in (c for c in vehc.children if c.tag == "MDXN"):
        for drsp in (c for c in mdxn.children if c.tag == "DRSP"):
            if len(drsp.children) > ENTRY_LIMIT:
                problems.append(f"DRSP has {len(drsp.children)} children (> {ENTRY_LIMIT})")
    sizes["VEHC"] = total
    return sizes, problems


def clamp_lods(text: str, available: set[int]) -> dict[int, int]:
    """Masks -> Forza LODs, each moved to the nearest LOD the car has (coarser first)."""

    def near(lod: int) -> int:
        if lod in available:
            return lod
        lower = [x for x in available if x < lod]
        return max(lower) if lower else min(available)

    return {mask: near(lod) for mask, lod in forza2dsf.parse_lods(text).items()}


def forza_sound_plan(
    args,
    stream,
    entries,
    media: str,
    game: str,
    folder: Path,
    gamedb: Path | None,
    isos,
    sound: int | None,
    log,
    package: str = "",
    *,
    info=None,
):
    """(engine_sound.Plan or None, report) for the car's own Forza engine sound
    (src/dsfforza/convert/engine_sound.py, research/engine-sound.md): its Forza loops, its engine
    type and the vanilla template banks to try, best engine match first (an explicit
    --sound-host before them). None, with the reason, when it is disabled or the
    car's Forza audio can't be resolved; the car then keeps the host's sound. package: a
    DLC car's own pack, mounted between FM4 discs 1 and 2 (its cached identity with no ISOs)."""
    if getattr(args, "no_forza_sound", False):
        return None, {"ok": False, "reason": "disabled (--no-forza-sound)"}
    from dsfforza.build import host_select
    from dsfforza.convert import engine_sound

    try:
        index = engine_sound.vanilla_index(args.dsf)
        if info is None:
            db = gamedb or extract_gamedb([] if getattr(args, "cache_only", False) else isos, game, args.cache)
            info = host_select.forza_info(media, {game: db} if db else None, game, folder)
        ranking = host_select.rank(info, host_select.survey(args.dsf), allow_special=True, mode="sound")
        templates = engine_sound.template_order(
            index, [r.id for r in ranking], [sound] if isinstance(sound, int) else []
        )
        forza = engine_sound.forza_engine(media, game, isos, args.cache / "sound", package=package or None)
        engine_sound.pick_emissions(forza)
    except (LookupError, ValueError, OSError, RuntimeError, sqlite3.Error, SystemExit) as error:
        reason = (
            f"{type(error).__name__}: {error}"
            if not isinstance(error, (LookupError, SystemExit))
            else str(error).strip("'\"")
        )
        log(f"  forza sound: {media}: {reason}; keeping the host's sound")
        return None, {"ok": False, "reason": reason}
    etype = engine_sound.engine_type(info.engine.cylinders, info.engine.layout)
    log(
        f"  forza sound: idle {forza['idle']:g}, redline {forza['redline']:g}, "
        + ", ".join(f"{e} {v['bank']} ({len(v['loops'])} loops)" for e, v in forza["emissions"].items())
        + f"; {info.engine.text()} -> engine type {engine_sound.ENGINE_TYPES.get(etype, 'template')}"
        + f"; templates {templates}"
        + (f"; {forza['et_substitute']}" if forza.get("et_substitute") else "")
    )
    plan = engine_sound.Plan(
        stream, entries, media, game, forza, templates, index["reserved"], etype, info.engine.text(), log
    )
    return plan, {"ok": False, "reason": "not built"}


def fit_forza_sound(stream, full, plan, nonr_limit, mdxn_max, log) -> dict:
    """Install the plan's first candidate (template, loop length) under which the
    full entry's NONR fits its SSLP buffer; keep the clone's own VSRT when none does.

    With the Forza bank the VO3D's p596 becomes 0. FUN_008B2370 sends the sound
    rpm + p596 * (rpm^2 / p42 - rpm) and p596 is read nowhere else; the host's value was set
    for the host's own bank, and Forza's loops play at audio rpm / rpm_sample, linear in the
    engine rpm (research/engine-sound.md). p40, p42 and p364 bound the vehicle_rpm the bank
    is built for (engine_sound.vehicle_rpm_span)."""
    from dsfforza.build import handling
    from dsfforza.convert import engine_sound

    nonr = child(full, "NONR")
    at = next(n for n, c in enumerate(nonr.children) if c.tag == "VSRT")
    original = nonr.children[at]
    vo3d_entry = child(nonr, "VO3D")
    host_vo3d = payload(stream, vo3d_entry)
    vo3d = handling.VO3D.parse(host_vo3d)
    plan.set_engine_rpm((vo3d.get(40), vo3d.get(42), vo3d.get(364)))
    shape = vo3d.get(engine_sound.VO3D_AUDIO_SHAPE)
    vo3d.params[engine_sound.VO3D_AUDIO_SHAPE] = 0.0
    vo3d_entry.payload = vo3d.build()  # before the size check: a VO3D without p596 grows a record
    over = []
    for candidate in plan.candidates():
        dropped = engine_sound.install(full, candidate.sbak, candidate.vsvh, stream)
        _, problems = check_entry(full, 0, nonr_limit, mdxn_max)
        nonr_over = [p for p in problems if p.startswith("NONR")]
        if not nonr_over:
            log(f"  forza sound: p596 {shape:g} -> 0 (the rpm sent to the bank is linear in the engine rpm)")
            return {"ok": True, **dropped, **candidate.report, "p596": [shape, 0.0], "_sound": candidate}
        over.append(f"template {candidate.report['template']} at {candidate.report['max_seconds']} s: {nonr_over[0]}")
        log(f"  forza sound: {over[-1]}")
        nonr.children[at] = original
    nonr.children[at] = original
    vo3d_entry.payload = host_vo3d  # the host's sound keeps the host's p596
    reason = "; ".join(plan.failures + over) or "no usable template"
    log(f"  forza sound: none fits ({reason}); keeping the host's sound")
    return {"ok": False, "reason": reason}


def _apply_post_convert(
    stream,
    full,
    spool_id: int,
    car_name: str,
    gamedb: Path | None,
    host: int,
    args,
    forza_sound,
    forza_sound_report: dict | None,
    nonr_limit,
    mdxn_max,
    log,
    report: dict,
    retry_cache: dict,
    *,
    host_free: bool | None = None,
) -> dict:
    """Run handling, wheel settle, and forza sound on `full`, reusing cached NONR payloads
    across LOD/rotor retries when VO3D/UPVH/NONR inputs are byte-identical."""
    import copy as _copy

    nonr = child(full, "NONR")
    vo3d_e, upvh_e = child(nonr, "VO3D"), child(nonr, "UPVH")
    vsrt_idx = next((i for i, c in enumerate(nonr.children) if c.tag == "VSRT"), None)
    use_host_free = bool(getattr(args, "host_free", False)) if host_free is None else host_free
    key = (
        "_post_convert",
        payload(stream, vo3d_e),
        payload(stream, upvh_e),
        entry_size(nonr),
        not args.no_handling,
        args.handling,
        use_host_free,
        not getattr(args, "no_settle", False),
        forza_sound is not None,
    )
    hit = retry_cache.get(key)
    if hit is not None:
        vo3d_out, upvh_out, vsrt_out, handling_rep, settle_rep, sound_rep = hit
        vo3d_e.payload = vo3d_out
        upvh_e.payload = upvh_out
        if vsrt_idx is not None and vsrt_out is not None:
            nonr.children[vsrt_idx] = _copy.deepcopy(vsrt_out)
        if handling_rep is not None:
            report["handling"] = _copy.deepcopy(handling_rep)
        if settle_rep is not None:
            report["placement"]["settle"] = _copy.deepcopy(settle_rep)
        return dict(sound_rep)
    handling_rep = settle_rep = None
    if not args.no_handling:
        handling_rep = apply_handling(
            stream,
            full,
            spool_id,
            car_name,
            gamedb,
            log,
            host=host,
            mode=args.handling,
            host_free=use_host_free,
            report=report,
        )
        report["handling"] = handling_rep
    if not getattr(args, "no_settle", False):  # on the final VO3D
        settle_rep = forza2dsf.settle_wheels(stream, full, log)
        report["placement"]["settle"] = settle_rep
    forza_report = dict(forza_sound_report or {"ok": False, "reason": "disabled (--no-forza-sound)"})
    if forza_sound is not None:
        forza_report = fit_forza_sound(stream, full, forza_sound, nonr_limit, mdxn_max, log)
    retry_cache[key] = (
        payload(stream, vo3d_e),
        payload(stream, upvh_e),
        _copy.deepcopy(nonr.children[vsrt_idx]) if vsrt_idx is not None else None,
        _copy.deepcopy(handling_rep) if handling_rep is not None else None,
        _copy.deepcopy(settle_rep) if settle_rep is not None else None,
        dict(forza_report),
    )
    return forza_report


_SHARED_MACOS_CACHE: dict[tuple[int, int, int], tuple[object, dict, dict]] = {}


def _shared_build_materials(stream, entries) -> tuple[dict, dict]:
    """`(blur_materials, glass_materials)` from the archive's SSIC, scanned once per SSIC object."""
    import weakref

    ssic = next((e for e in entries if e.tag == "SSIC"), None)
    key = (id(ssic), getattr(ssic, "offset", -1), getattr(ssic, "size", -1)) if ssic is not None else None
    if key is not None:
        hit = _SHARED_MACOS_CACHE.get(key)
        if hit is not None and hit[0]() is ssic:
            return hit[1], hit[2]
    all_uids = (*dsf_materials.SPOKE_DISC_MATERIALS, *dsf_materials.WHEEL_RIM_TEMPLATES, *dsf_materials.GLASS_TEMPLATES)
    found = dsf_materials.shared_macos(stream, entries, all_uids)
    blur = {
        u: found[u] for u in (*dsf_materials.SPOKE_DISC_MATERIALS, *dsf_materials.WHEEL_RIM_TEMPLATES) if u in found
    }
    glass = {u: found[u] for u in dsf_materials.GLASS_TEMPLATES if u in found}
    if key is not None:
        if len(_SHARED_MACOS_CACHE) >= 4:
            _SHARED_MACOS_CACHE.clear()
        with contextlib.suppress(TypeError):
            _SHARED_MACOS_CACHE[key] = (weakref.ref(ssic), blur, glass)
    return blur, glass


def _transmission_info(gamedb: Path | None, media: str) -> tuple[bool, int | None]:
    """Read `(is_cvt, num_forward_gears)` from Forza's `List_UpgradeDrivetrainTransmission`."""
    if gamedb is None or not Path(gamedb).is_file():
        return False, None
    con = sqlite3.connect(f"{Path(gamedb).resolve().as_uri()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        cols = {r[1].lower() for r in con.execute("PRAGMA table_info(List_UpgradeDrivetrainTransmission)")}
        if not cols:
            return False, None
        row = con.execute(
            "SELECT t.* FROM Data_Car c "
            "JOIN List_UpgradeDrivetrain d ON d.Ordinal = c.Id AND d.IsStock = 1 "
            "JOIN List_UpgradeDrivetrainTransmission t ON t.DrivetrainID = d.DrivetrainID AND t.IsStock = 1 "
            "WHERE c.MediaName = ? COLLATE NOCASE LIMIT 1",
            (media,),
        ).fetchone()
        if row is None:
            return False, None
        is_cvt = "cvtshifttime" in cols and row["CVTShiftTime"] is not None and float(row["CVTShiftTime"]) > 0.0
        n_total = int(row["NumGears"] or 0) if "numgears" in cols else 0
        fwd = sum(
            1
            for i in range(1, n_total)
            if f"gearratio{i}" in cols and row[f"GearRatio{i}"] is not None and float(row[f"GearRatio{i}"]) > 0.0
        )
    except sqlite3.Error:
        return False, None
    else:
        return is_cvt, (fwd if n_total > 0 else None)
    finally:
        con.close()


def _sport_roof_clearance(
    car: forza2dsf.ForzaCar,
    gamedb: Path | None,
    *,
    exterior_lod: int = 1,
    retry_cache: dict | None = None,
    hd_dash: bool = False,
    game: str = "",
) -> float | None:
    """Physical head-to-roof clearance (m) under `DriverSport` (RIG_SPORT) against Forza's
    outer exterior roof (translation-invariant in dy/dz; negative promotes to `DriverSport_t`)."""
    from dsfforza.convert import vehicle_cameras
    from dsfforza.convert.cockpit import occupant

    wheel_centre = wheel_axis = wheel_radius = None
    sections = car.scene.cockpit if car.scene is not None else cockpit.load_cockpit(car.folder, car.name) or []
    fit_key = ("cockpit_fit", hd_dash, gamedb)
    cf = None
    if retry_cache is not None and fit_key in retry_cache:
        cached_fit = retry_cache[fit_key]
        if not isinstance(cached_fit, ValueError):
            cf = cached_fit
    else:
        try:
            cf = cockpit.fit(
                sections,
                car.name,
                [gamedb] if gamedb and game != "FH4" else [],
                folder=car.folder,
                main_sections=car.sections,
                hd_dash=hd_dash,
                pod_source=gamedb,
                rake_pose=car.scene.rake_pose if car.scene is not None else None,
            )
            if car.scene is not None:
                for family, (gauge, calibration) in car.scene.gauges.items():
                    cf.gauges[family] = gauge
                    cf.calibration[family] = calibration
            if retry_cache is not None:
                import dataclasses as _dc

                retry_cache[fit_key] = _dc.replace(
                    cf,
                    gauges=dict(cf.gauges),
                    needles=dict(cf.needles),
                    calibration=dict(cf.calibration),
                    unturned=list(cf.unturned),
                )
        except ValueError as error:
            if retry_cache is not None:
                retry_cache[fit_key] = error
            cf = None
    if cf is not None and getattr(cf, "wheel", None) is not None:
        wheel_centre = cf.wheel.centre
        wheel_axis = cf.wheel.axis
        wheel_radius = cf.wheel.radius
    if wheel_centre is None or wheel_axis is None or wheel_radius is None:
        return None
    place0 = forza2dsf.Placement(0.0, 0.0)
    centre = place0.point(wheel_centre)
    axis = cockpit.geometry._norm(place0.normal(wheel_axis))
    if axis[2] > 0.0:
        axis = (-axis[0], -axis[1], -axis[2])
    shift = cockpit.hand_shift(centre, axis, wheel_radius)
    pivot = cockpit.geometry._add(centre, shift)
    ident_q = (0.0, 0.0, 0.0, 1.0)
    seat = cockpit.seat_for_marker(pivot, ident_q)
    cabin = {n.lower() for n in cockpit.geometry.MAIN_CABIN}
    avail = {sub.lod for s in car.body for sub in s.subsections if sub.lod > 0}
    lod = exterior_lod if exterior_lod in avail else (min(avail) if avail else exterior_lod)
    roof_tris = vehicle_cameras.section_triangles([s for s in car.body if s.name.lower() not in cabin], place0, lod)
    _, clearance = cockpit.roof_drop(seat, ident_q, roof_tris, rig=occupant.RIG_SPORT)
    return clearance


def derive_host_free_vsct(
    car: forza2dsf.ForzaCar,
    info,
    gamedb: Path | None,
    *,
    exterior_lod: int = 1,
    retry_cache: dict | None = None,
    hd_dash: bool = False,
    game: str = "",
) -> clone_vehicle.VsctSpec:
    """Derive host-free SSIC VSCT specification from Forza metadata and cabin roof geometry."""
    body = (getattr(info, "body", None) or "sedan") if info is not None else "sedan"
    year = getattr(info, "year", None) if info is not None else None
    is_cvt, num_gears = _transmission_info(gamedb, car.name)
    clearance = (
        _sport_roof_clearance(
            car, gamedb, exterior_lod=exterior_lod, retry_cache=retry_cache, hd_dash=hd_dash, game=game
        )
        if body.strip().lower() in clone_vehicle.VSCT_SPORT_RIG_BODIES
        else None
    )
    return clone_vehicle.derive_vsct_spec(
        car.name,
        body=body,
        year=year,
        is_cvt=is_cvt,
        num_gears=num_gears,
        sport_roof_clearance=clearance,
    )


def vsct_spec_from_dict(data: dict | None) -> clone_vehicle.VsctSpec | None:
    """Deserialize a `VsctSpec` dict from a build report / manifest / merge plan."""
    if not isinstance(data, dict) or "name" not in data or "occupant_rig" not in data or "category" not in data:
        return None
    return clone_vehicle.VsctSpec(
        name=str(data["name"]),
        occupant_rig=int(data["occupant_rig"]),
        category=int(data["category"]),
        vehicle_type=int(data.get("vehicle_type", clone_vehicle.VSCT_VEHICLE_TYPE_NORMAL)),
        shift_up=int(data.get("shift_up", 0)),
        shift_down=int(data.get("shift_down", 0)),
        is_automatic=int(data.get("is_automatic", 0)),
    )


def build_car(
    stream,
    entries,
    host: int,
    spool_id: int,
    car: forza2dsf.ForzaCar,
    dims,
    args,
    nonr_limit,
    mdxn_max,
    log,
    gamedb: Path | None = None,
    sound: int | None = None,
    forza_sound=None,
    forza_sound_report: dict | None = None,
    same_vehicle: str | None = None,
    animation: forza_animation.Source | None = None,
    game: str = "",
    info=None,
) -> tuple[list, dict]:
    """Clone + convert, stepping down LODs until every entry fits. Returns the
    three VEHC entries (not yet registered) and a report. forza_sound (an
    engine_sound.Plan from forza_sound_plan) replaces the clone's engine sound.
    same_vehicle (host_select.same_vehicle): why the host is the Forza car's own
    vehicle; its interior then stays when the Forza cockpit is a placeholder.

    args.probe_attempts (port_batch: how many attempts the car took last time, kept only
    when only its full entry was ever over): the attempts before that one convert the full
    entry alone (forza2dsf full_only: byte for byte the whole conversion's full entry,
    without the interior and exterior work) and check it; the decisions are the same, the
    interior and exterior being under their limits at those attempts as they were then. The
    attempt where the full entry fits (the remembered one or earlier) is converted whole, and
    the loop goes on as before if that one doesn't fit."""
    read_limit = read_capacity(args)
    atlas_size = primary_atlas_size(read_limit, mdxn_max)

    def check(vehc, kind):
        return check_entry(vehc, kind, nonr_limit, mdxn_max, read_limit)

    available = {sub.lod for s in car.body for sub in s.subsections if sub.lod > 0}
    probes = max(0, (getattr(args, "probe_attempts", None) or 1) - 1)
    full_ladder = [args.lods] if args.lods else list(FULL_LADDER)
    ext_ladder = [args.exterior_lod] if args.exterior_lod else list(EXTERIOR_LADDER)
    fi = ei = 0
    attempts = []
    use_cockpit = not args.no_cockpit
    want_calipers = not getattr(args, "no_brake_calipers", False)
    use_calipers = want_calipers
    candidate = None
    rotor_mode: bool | str = not getattr(args, "no_brake_rotors", False)
    retry_cache: dict = {}
    interior_ok = exterior_ok = False

    def _retry_calipers() -> None:
        nonlocal use_calipers, interior_ok, exterior_ok
        if want_calipers and rotor_mode:
            use_calipers = True
            interior_ok = exterior_ok = False
            _drop_caliper_retry_entries(retry_cache)

    blur_materials, glass_materials = _shared_build_materials(stream, entries)
    has_middle_axle = getattr(dims, "middle_axle", None) is not None
    raw_host_free = bool(getattr(args, "host_free", False))
    raw_hf_hierarchy = bool(getattr(args, "host_free_hierarchy", False))
    if has_middle_axle and (raw_host_free or raw_hf_hierarchy):
        log(
            f"{car.name}: 6-wheel vehicle (dims.middle_axle is set); disabling host-free mode "
            "(host-free hierarchy supports 4-wheel cars only)"
        )
    host_free = raw_host_free and not has_middle_axle
    if host_free and sound is None:
        sound = HOST_FREE_SOUND_FALLBACK_ID
    vsct_spec = None
    if host_free:
        vsct_spec = derive_host_free_vsct(
            car,
            info,
            gamedb,
            exterior_lod=ext_ladder[0],
            retry_cache=retry_cache,
            hd_dash=(atlas_size == HD_ATLAS_SIZE),
            game=game,
        )
        host_rig = cockpit.vsct_rig(stream, entries, host, rig=vsct_spec.occupant_rig)
        log(
            f"  host-free VSCT: name={vsct_spec.name!r} rig={vsct_spec.occupant_rig} "
            f"({cockpit.occupant.VSCT_RIG_MAP[vsct_spec.occupant_rig]}) "
            f"cat={vsct_spec.category:#04x} auto={vsct_spec.is_automatic}"
        )
    else:
        host_rig = cockpit.vsct_rig(stream, entries, host)
    uid_key = f"{game.lower()}:{car.name}" if game else car.name
    host_free_hierarchy = (raw_hf_hierarchy or host_free) and not has_middle_axle
    fh4_engine = None
    if game == "FH4" and gamedb and (args.damage or host_free_hierarchy):
        from dsfforza.convert import damage

        fh4_engine = damage.engine_placement(car.name, (gamedb,))
    while True:
        probe = len(attempts) < probes  # the full entry alone (see above)
        lods = clamp_lods(full_ladder[fi], available)
        shadow = clamp_lods(f"1:{SHADOW_LOD}", available)[1]
        exterior_lod = clamp_lods(f"2:{ext_ladder[ei]}", available)[2]
        clones = clone_vehicle.make_clones(stream, entries, host, spool_id, args.vehc_name or car.name[:31])
        sound_report = None
        if sound is not None and sound != host:
            sound_report = clone_vehicle.copy_sound(stream, entries, clones[0], sound, spool_id)
        renewed = 0
        if not args.share_host_uids:
            renewed = len(clone_vehicle.renew_uids(stream, clones, uid_prefix("renew", uid_key)))
        opts = forza2dsf.ConvertOptions(
            lods=lods,
            shadow_lod=shadow,
            exterior_lod=exterior_lod,
            keep_host_materials=True,
            textures=None if args.textures == "none" else args.textures,
            atlas_size=atlas_size,
            merge_submodels=True,
            uid_seed=uid_prefix("geometry", uid_key),
            cockpit=use_cockpit,
            chase_cabin=not args.no_chase_cabin and use_cockpit,
            exterior_check=lambda vehc: check(vehc, 2)[1],
            recover_cabin=spool_limits.recover_cabin,
            full_check=((lambda vehc: check(vehc, 0)[1]) if interior_ok and exterior_ok else None),
            # FH4 supplies its own scene geometry and materials. Disc camera
            # and damage readers have not been verified against the PC fields.
            # Use the PC export only in post-conversion.
            gamedbs=[gamedb] if gamedb and game != "FH4" else [],
            glass_links=args.glass_links,
            same_vehicle_host=same_vehicle,
            plates=not getattr(args, "no_plates", False),
            exhaust=not getattr(args, "no_exhaust", False),
            split_rear_wheel=not getattr(args, "no_rear_wheel_part", False),
            cockpit_opts=cockpit.CockpitOptions(
                # FH4 has a complete cockpit draw group including its own outer panels.
                shell=game != "FH4",
                headlights=game == "FH4",
                mdxn_limit=mdxn_max[1],
                read_limit=read_limit,
                atlas_size=atlas_size,
            )
            if use_cockpit
            else None,
            wheel_blur=not getattr(args, "no_wheel_blur", False),
            brake_rotors=rotor_mode,
            brake_calipers=use_calipers,
            blur_materials=blur_materials,
            glass_materials=glass_materials,
            full_only=probe,
            retry_cache=retry_cache,
            occupant_rig=host_rig,
            host_free_hierarchy=host_free_hierarchy,
            pod_camera_db=gamedb
            if host_free and not getattr(args, "no_handling", False) and getattr(args, "handling", "dsf") == "dsf"
            else None,
            backing_camera_vo3d=_backing_camera_vo3d(
                car,
                gamedb,
                host_free=host_free,
                handling_mode=getattr(args, "handling", "dsf"),
                no_handling=getattr(args, "no_handling", False),
                retry_cache=retry_cache,
            ),
        )
        if args.damage:  # src/dsfforza/convert/damage/
            from dsfforza.convert import damage

            opts.damage = True
            opts.damage_opts = damage.DamageOptions(hull=args.damage == "hull", engine=fh4_engine)
            if getattr(car, "scene", None) is not None:
                opts.active_aero = car.scene.panel_groups
            elif animation is not None:
                from dsfforza.convert import active_aero

                opts.active_aero = lambda body, place, donor: active_aero.all_groups(animation, body, place, donor)
        elif host_free_hierarchy and fh4_engine is not None:
            from dsfforza.convert import damage

            opts.damage_opts = damage.DamageOptions(engine=fh4_engine)
        report = forza2dsf.convert(stream, clones[0], clones[2], car, dims, opts, log=log, interior=clones[1])
        early_over = bool(report.pop("full_already_over", False))
        forza_report = dict(forza_sound_report or {"ok": False, "reason": "disabled (--no-forza-sound)"})
        if not early_over:
            forza_report = _apply_post_convert(
                stream,
                clones[0],
                spool_id,
                car.name,
                gamedb,
                host,
                args,
                forza_sound,
                forza_sound_report,
                nonr_limit,
                mdxn_max,
                log,
                report,
                retry_cache,
                host_free=host_free,
            )
        # Test the finished entry including sound and handling before reducing
        # artwork, calipers, the cabin, rotors or any driving LOD.
        if game == "FH4" and report.get("damage", {}).get("forzavista") and (early_over or check(clones[0], 0)[1]):
            from dsfforza.convert import fh4_forzavista

            log(f"{car.name}: retrying the same LODs without Forzavista detail")
            car = fh4_forzavista.without_detail(car)
            continue
        caliper_blob = None
        if not early_over and "suspension" in report:
            from dsfforza.convert.forza2dsf import suspension

            suspension.settle(stream, clones[0], None if probe else clones[2], report["suspension"])
        if not early_over and "brake_calipers" in report:
            calipers.settle(stream, clones[0], None if probe else clones[2], report["brake_calipers"])
            if "decals" in report:
                caliper_blob = calipers.texture_blob(clones[0], report["decals"])
            if check(clones[0], 0)[1]:
                spool_limits.compact_materials(child(child(clones[0], "MDXN"), "DRSP"))
                if "decals" in report and check(clones[0], 0)[1]:
                    calipers.fit_texture(clones[0], report["decals"], lambda vehc: check(vehc, 0)[1], log)
        if "decals" in report:
            from dsfforza.convert import decals

            decals.fit(clones[0], report["decals"], lambda vehc: check(vehc, 0)[1], log)
        checks = {kind: check(clones[kind], kind) for kind in ((0,) if (probe or early_over) else (0, 1, 2))}
        if not probe and not early_over:
            if not checks[1][1]:
                interior_ok = True
            if not checks[2][1]:
                exterior_ok = True
        if probe and not checks[0][1]:  # the full entry fits: convert this attempt whole
            log(f"{car.name}: the full entry fits at LODs {lods} (size check); converting the car")
            probes = len(attempts)
            continue
        attempts.append(
            {
                "lods": {str(m): v for m, v in lods.items()},
                "exterior_lod": exterior_lod,
                "brake_rotors": bool(report.get("brake_rotors")),
                "brake_calipers": sorted(report.get("brake_calipers", {})),
                "problems": {k: p for k, (_, p) in checks.items() if p},
            }
        )
        for kind, (sizes, problems) in checks.items():
            log(
                ("  (size check) " if probe else "")
                + f"  kind {kind}: "
                + ", ".join(f"{t} {v:#x}" for t, v in sizes.items())
                + (f"  OVER: {'; '.join(problems)}" if problems else "")
            )
        over = {kind for kind, (_, problems) in checks.items() if problems}
        if report.get("brake_calipers") and (over or calipers.needs_comparison(report)):
            if not over:
                candidate = (clones, report, checks, forza_report, caliper_blob)
            log(f"{car.name}: checking artwork and cabin budgets without calipers")
            use_calipers = False
            interior_ok = exterior_ok = False
            # Drop only entries carrying UPVH panel numbering or UPVH byte offsets; keep
            # caliper-independent work (blur disc, cutout/trim split, cockpit fit, plates,
            # textures/DDS, damage geometry grids/boxes).
            _drop_caliper_retry_entries(retry_cache)
            continue
        if candidate is not None:
            trial, trial_report, trial_checks, trial_sound, trial_blob = candidate
            if not over:
                calipers.restore_artwork(
                    trial[0],
                    trial_report,
                    clones[0],
                    report,
                    lambda v: check(v, 0)[1],
                    log,
                    caliper_blob=trial_blob,
                )
                trial_checks[0] = check(trial[0], 0)
            # Only the trial may have compacted full-entry materials. A
            # larger reference must not force a lower LOD if the trial
            # already fits and preserves all the reference detail.
            if not trial_checks[0][1] and calipers.keeps_detail(trial_report, report, rotor_mode=rotor_mode):
                attempts.pop()  # the reference build was only a comparison
                clones, report, checks, forza_report = trial, trial_report, trial_checks, trial_sound
                log(f"{car.name}: kept calipers with the same cabin, rotors and artwork")
                break
            log(f"{car.name}: omitted calipers to preserve the original detail")
            candidate = None
        if not over:
            if rotor_mode is True and report.get("brake_rotors_crowded_cabin"):
                # keep the LOD-0 chase cabin over heavy rotor detail behind the spokes
                log(f"{car.name}: full brake rotors crowded out the chase cabin; retrying with plain brake rotors")
                rotor_mode = "plain"
                _retry_calipers()
                continue
            break
        if 1 in over:
            if not use_cockpit:
                raise SystemExit(f"{car.name}: the interior entry is over the limits; it is the host's own")
            log(f"{car.name}: the converted interior is over the limits; keeping the host's interior")
            use_cockpit = False
            _retry_calipers()
            continue
        if rotor_mode is True and over & {0, 2} and report.get("brake_rotors_simplifiable"):
            # simplify heavy rotors to plain discs (rebuilding the matching blur ramp) before dropping them
            log(f"{car.name}: over the limits; retrying with plain brake rotors")
            rotor_mode = "plain"
            _retry_calipers()
            continue
        if rotor_mode and over & {0, 2} and report.get("brake_rotors"):
            # the brake rotors give way before the body's detail does
            log(f"{car.name}: over the limits; retrying without the brake rotors")
            rotor_mode = False
            continue
        stepped = False
        if 0 in over and fi + 1 < len(full_ladder):
            fi, stepped = fi + 1, True
        if 2 in over and ei + 1 < len(ext_ladder):
            ei, stepped = ei + 1, True
        if not stepped:
            raise SystemExit(f"{car.name}: over the size limits at the coarsest LODs; see the log above")
        log(f"{car.name}: over the limits, retrying with coarser LODs")
        _retry_calipers()
    chosen = forza_report.pop("_sound", None)
    # Release conversion retry/texture/pool caches before optional audio WAV preview writes
    # so audio buffers do not stack on top of geometry/texture peak RAM.
    retry_cache.clear()
    if chosen is not None:
        out = getattr(args, "forza_sound_dir", None) if getattr(args, "sound_previews", False) else None
        if out:
            import gc

            from dsfforza.convert import forza_materials as _fm
            from dsfforza.convert import trim_art as _trim_art
            from dsfforza.formats import carbin as _carbin

            _fm._DECODED.clear()
            _trim_art._OCCLUDER_CACHE.clear()
            _carbin._POOL_ARRAYS.clear()
            gc.collect()
        r = chosen.report
        log(
            f"  forza sound: template {r['template']}, bank {r['bank_id']}, SBAK {r['sbak_bytes']:#x}, "
            + ", ".join(
                f"set {k} {s['emission']} {s['bank']} {len(s['loops'])}/{s['available']} loops "
                f"pitch {r['pitch'][k]['pitch']} (loudest loop {r['pitch'][k]['pitch_main']})"
                for k, s in r["sets"].items()
            )
            + f", engine type {r['engine_type']['state']}"
        )
        if out:
            chosen.write(Path(out) / car.name)
            forza_report["previews"] = str(Path(out) / car.name)
    if vsct_spec is not None:
        import dataclasses as _dc

        report["vsct"] = _dc.asdict(vsct_spec)
    if host_free and (gamedb is not None or game != "FH4"):
        from dsfforza.build import vehiclestats_meta

        try:
            vs_meta = vehiclestats_meta.derive(
                car.name,
                [gamedb] if gamedb else None,
                game=game or None,
                bars=(report.get("handling") or {}).get("bars"),
            )
        except (KeyError, ValueError, sqlite3.Error) as error:
            log(f"  host-free vehicleStats: {car.name} not derived ({error})")
        else:
            report["vehicle_stats"] = vs_meta.to_lua_fields()
            log(
                f"  host-free vehicleStats: {vs_meta.year} {vs_meta.cylinders} {vs_meta.drivetrain} "
                f"{vs_meta.power_metric}kW/{vs_meta.weight_metric}kg "
                f"tier={vs_meta.tier} price={vs_meta.price} group={vs_meta.online_group}"
            )
    report.update(
        {
            "lods": {"full": {str(m): v for m, v in lods.items()}, "shadow": shadow, "exterior": exterior_lod},
            "attempts": attempts,
            "renewed_uid_count": renewed,
            "sound": sound_report or {"sound_host": host},
            "forza_sound": forza_report,
            "sizes": {str(kind): dict(sizes.items()) for kind, (sizes, _) in checks.items()},
        }
    )
    return clones, report


# VO3D parameters written by forza2dsf.convert() before apply_handling() that
# host-free synthesize_vo3d() must preserve on top of its synthesized defaults:
# - cockpit eye & look-at (p430..435), driver hand offsets/rim grip (p538, p559, p87, p95),
#   and speedometer dial range (p605, plus p606 when Forza cockpit wrote it);
# - bonnet camera (p535..537) when Forza's windscreen placed it (otherwise synthesize_vo3d's
#   5-neighbor catalog medoid supplies it, avoiding template 266's sedan mount on open-top cars).
_COCKPIT_OVERLAY_PIDS = (87, 95, 430, 431, 432, 433, 434, 435, 538, 559, 605)
_BONNET_OVERLAY_PIDS = (535, 536, 537)


def _extract_forza_overlays(base_params: dict[int, float], report: dict | None = None) -> dict[int, float]:
    """Return the pre-handling Forza VO3D overlays written during convert()."""
    overlays = {pid: base_params[pid] for pid in _COCKPIT_OVERLAY_PIDS if pid in base_params}
    if 606 in base_params and (report is None or "cockpit" in report):
        overlays[606] = base_params[606]
    if report is None or bool((report.get("bonnet_camera") or {}).get("vo3d")):
        for pid in _BONNET_OVERLAY_PIDS:
            if pid in base_params:
                overlays[pid] = base_params[pid]
    return overlays


def _backing_camera_vo3d(
    car,
    gamedb: Path | None,
    *,
    host_free: bool,
    handling_mode: str,
    no_handling: bool,
    retry_cache: dict | None,
) -> bytes | None:
    """Synthesized host-free VO3D for FH4 backing recession so Panel.bind reads the car's
    final p542/p583 camera advances instead of template 266's VO3D (#1140). Hub offsets
    only re-anchor the chassis and never enter SYNTH_NON_HANDLING_SETS['cockpit_look']."""
    if (
        not host_free
        or no_handling
        or handling_mode not in ("dsf", "fh4")
        or gamedb is None
        or getattr(getattr(car, "scene", None), "digital_panel", None) is None
    ):
        return None
    cache_key = ("backing_camera_vo3d", car.name, gamedb, handling_mode)
    if retry_cache is not None and cache_key in retry_cache:
        return retry_cache[cache_key]
    from dsfforza.build import handling_dsf

    try:
        params, _ = handling_dsf.synthesize_vo3d(
            car.name, [gamedb], hub_y=0.0, axle_mid=0.0, log=lambda _: None, fh4=handling_mode == "fh4"
        )
        raw = handling.VO3D(0, params).build()
    except (SystemExit, LookupError, ValueError, sqlite3.Error):
        raw = None
    if retry_cache is not None:
        retry_cache[cache_key] = raw
    return raw


def apply_handling(
    stream,
    full,
    spool_id: int,
    media: str,
    gamedb: Path | None,
    log,
    host: int | None = None,
    mode: str = "dsf",
    *,
    host_free: bool = False,
    report: dict | None = None,
) -> dict:
    """Replace the clone's VO3D. mode "dsf" (default, src/dsfforza/build/handling_dsf.py): the host's
    VO3D changed only where Reflections' own fleet rules say the car's specs require
    it, with steering/assist/tyre/suspension sets from similar hosts (or, with
    ``host_free=True``, synthesized from FUN_0088AC20 defaults via ``synthesize_vo3d``
    with zero dependency on the template host's VO3D). Mode "fh4" applies the same rules
    with the FH4 export as the only donor-ranking source. Mode "forza" (src/dsfforza/build/handling.py): mass, inertia, torque curve, gearbox,
    top speed, drive split, wheelbase and CoG from Forza; springs, dampers and tyres
    scaled from the host by mass. Runs after the hub patch, so the hierarchy already
    has the Forza wheelbase."""
    if gamedb is None:
        log(f"  handling: no gamedb.slt for {media}; keeping the host's")
        return {"source": "host"}
    nonr = child(full, "NONR")
    vo3d_entry, upvh_entry = child(nonr, "VO3D"), child(nonr, "UPVH")
    try:
        forza = handling.load_forza(media, [gamedb])
    except (SystemExit, LookupError, ValueError, sqlite3.Error) as error:
        log(f"  handling: {media} not usable in {gamedb.name} ({error}); keeping the host's")
        return {"source": "host", "error": str(error)}
    if host_free and mode in ("dsf", "fh4"):
        from dsfforza.build import handling_dsf

        base = handling.VO3D.parse(payload(stream, vo3d_entry))
        _, _, hub_y, axle_mid = handling.hub_geometry(payload(stream, upvh_entry))
        overlays = _extract_forza_overlays(base.params, report)
        params, rep = handling_dsf.synthesize_vo3d(
            media,
            [gamedb],
            hub_y=hub_y,
            axle_mid=axle_mid,
            forza_overlays=overlays,
            log=log,
            fh4=mode == "fh4",
        )
        vo3d_entry.payload = handling.VO3D(base.spool_id, params, base.version).build()
        return rep
    if mode in ("dsf", "fh4") and host is not None:
        from dsfforza.build import handling_dsf

        base = handling.VO3D.parse(payload(stream, vo3d_entry))
        params, rep = handling_dsf.apply(dict(base.params), host, media, [gamedb], log=log, fh4=mode == "fh4")
        vo3d_entry.payload = handling.VO3D(base.spool_id, params, base.version).build()
        return rep
    host = handling.Host(
        spool_id,
        handling.VO3D.parse(payload(stream, vo3d_entry)),
        *handling.hub_geometry(payload(stream, upvh_entry)),
    )
    vo3d, changes = handling.build_vo3d(host, forza)
    vo3d_entry.payload = vo3d.build()
    log(
        f"  handling: {len(changes)} parameters from {gamedb.name} ({forza.mass:.0f} kg, {forza.drive}, "
        f"redline {forza.redline:.0f})"
    )
    return {"source": gamedb.name, "changed": len(changes), "mass": round(forza.mass, 1), "drive": forza.drive}


_CALIPER_RETRY_KEEP = frozenset(
    {
        "blur_disc",
        "_cut_trim_sets",
        "cockpit_fit",
        "_pe_sets",
        "tex_plan",
        "tex_dds",
        "dmg_boxes",
        "_dmg_grids",
        "_dmg_disp_cache",
        "_dmg_uv1_cache",
        "hf_gen",
    }
)


def _drop_caliper_retry_entries(retry_cache: dict) -> None:
    """Keep only caliper-independent retry_cache entries; drop everything tied to UPVH panel
    numbering, UPVH byte offsets, or unknown per-attempt state."""
    for key in list(retry_cache):
        tag = key[0] if isinstance(key, tuple) and key else key
        if tag not in _CALIPER_RETRY_KEEP:
            del retry_cache[key]


def uid_clashes(
    stream,
    entries,
    new_indices: set[int],
    *,
    base_uids: frozenset[bytes] | None = None,
) -> dict[int, list[str]]:
    """For each new VEHC, the resource and MODL part UIDs it defines that another
    VEHC defines too (both are keys of global tables in the game)."""
    from dsfforza.build import car_manager

    def defined(e) -> set[bytes]:
        if e.children is None:
            return car_manager._vehc_defined_uids(stream, e)
        return set(clone_vehicle.defined_uids(stream, e)) | set(clone_vehicle.part_uids(stream, e))

    if base_uids is not None:
        new_defs = {index: defined(entries[index]) for index in new_indices}
        new_counts: dict[bytes, int] = {}
        for uids in new_defs.values():
            for uid in uids:
                new_counts[uid] = new_counts.get(uid, 0) + 1
        out = {}
        for index, uids in new_defs.items():
            bad = sorted(u.hex() for u in uids if u in base_uids or new_counts[u] > 1)
            if bad:
                out[index] = bad
        return out

    owners: dict[bytes, set[int]] = {}
    cached_new: dict[int, set[bytes]] = {}
    for index, e in enumerate(entries):
        if e.tag == "VEHC":
            uids = defined(e)
            if index in new_indices:
                cached_new[index] = uids
            for uid in uids:
                owners.setdefault(uid, set()).add(index)
    out = {}
    for index in new_indices:
        uids = cached_new[index] if index in cached_new else defined(entries[index])
        bad = sorted(u.hex() for u in uids if len(owners[u]) > 1)
        if bad:
            out[index] = bad
    return out


def _vehc_forza_sound_ids(stream, vehc) -> frozenset[int]:
    """Defined Wwise IDs of a kind-0 VEHC's SBAK when it is a dsfforza bank, else empty."""
    from dsfforza.convert import engine_sound

    vsrt_ch = engine_sound._vsrt_children(stream, vehc)
    if not vsrt_ch:
        return frozenset()
    sbak_e = next((c for c in vsrt_ch if c.tag == "SBAK"), None)
    if sbak_e is None:
        return frozenset()
    try:
        is_forza, ids = engine_sound.bank_defined_ids(clone_vehicle.read_leaf(stream, sbak_e))
    except (ValueError, KeyError, struct.error):
        return frozenset()
    return ids if is_forza else frozenset()


def sound_clashes(
    stream,
    entries,
    new_kind0_indices: set[int],
    *,
    reserved: set[int] | frozenset[int] | None = None,
) -> dict[int, list[str]]:
    """For each new kind-0 VEHC carrying a dsfforza Wwise bank, the Wwise IDs (bank,
    HIRC objects, layers, media) it defines that collide with `reserved` (vanilla banks +
    WWiseDefault.pck) or with another new Forza bank in the archive. Non-Forza banks
    (cars keeping a vanilla host sound) intentionally share vanilla IDs and are skipped."""
    from dsfforza.convert import engine_sound
    from dsfforza.formats import wwise_bank as wb

    new_defs: dict[int, frozenset[int]] = {}
    new_counts: dict[int, int] = {}
    for index in new_kind0_indices:
        ids = _vehc_forza_sound_ids(stream, entries[index])
        if ids:
            new_defs[index] = ids
            for i in ids:
                new_counts[i] = new_counts.get(i, 0) + 1
    if not new_defs:
        return {}
    if reserved is None:
        base: set[int] = set()
        for index, e in enumerate(entries):
            if e.tag != "VEHC" or index in new_kind0_indices:
                continue
            vsrt_ch = engine_sound._vsrt_children(stream, e)
            sbak_e = next((c for c in vsrt_ch or () if c.tag == "SBAK"), None)
            if sbak_e is None:
                continue
            with contextlib.suppress(ValueError, KeyError, struct.error):
                base |= engine_sound.bank_ids(wb.Bank.parse(clone_vehicle.read_leaf(stream, sbak_e)), references=False)
    else:
        base = reserved
    out: dict[int, list[str]] = {}
    for index, ids in new_defs.items():
        bad = sorted(f"{i:08x}" for i in ids if i in base or new_counts[i] > 1)
        if bad:
            out[index] = bad
    return out


def _check_merge_clashes(stream, entries, cars: list[dict], dsf: Path, *, share_host_uids: bool) -> None:
    clashes = uid_clashes(stream, entries, {i for c in cars for i in c["vehc"]})
    if clashes and not share_host_uids:
        raise SystemExit(f"resource UID clashes: {clashes}")
    from dsfforza.convert import engine_sound

    reserved = engine_sound.vanilla_index(dsf)["reserved"] if dsf.is_file() else None
    sclashes = sound_clashes(stream, entries, {c["vehc"][0] for c in cars}, reserved=reserved)
    if sclashes:
        raise SystemExit(f"Wwise sound ID clashes: {sclashes}")


def lua_snippet(manifest: dict) -> str:
    def q(text) -> str:
        return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'

    lines = [
        f"-- Generated by tools/port_car.py for {Path(manifest['archive']).name}; do not edit.",
        "-- vehicleStats entries for the ported cars: a copy of the host's entry (badge, name",
        "-- strings, pictures, stat bars), plus the Forza names in dsfforzaName/dsfforzaMedia.",
        "-- tools/game/lua/dsfcars/clonetest.lua loads this file as dsfcars\\ported.lua.",
        "local ported = {",
        f"\tarchive = {q(Path(manifest['archive']).name)},",
        "\tids = { " + ", ".join(str(c["spool_id"]) for c in manifest["cars"]) + " },",
        "\tcars = {",
    ]
    for c in manifest["cars"]:
        make, model = _entry_make(c)
        bars = (c.get("handling") or {}).get("bars") or {}  # handling_dsf.stat_bars: HUD bars
        vs = c.get("vehicle_stats") if isinstance(c.get("vehicle_stats"), dict) else None
        extra_parts = [f"{k.lower()} = {v}" for k, v in bars.items()]
        if vs is not None:
            for k in (
                "cylinders",
                "drivetrain",
                "powerImperial",
                "powerMetric",
                "torqueImperial",
                "torqueMetric",
                "weightImperial",
                "weightMetric",
                "onlineGroup",
            ):
                if vs.get(k) not in (None, ""):
                    extra_parts.append(f"{k} = {q(vs[k])}")
            for k in ("tier", "price"):
                if isinstance(vs.get(k), int) and not isinstance(vs.get(k), bool):
                    extra_parts.append(f"{k} = {vs[k]}")
            bar_keys = {k.lower() for k in bars}
            for k in ("speed", "strength", "drift"):
                if k not in bar_keys and isinstance(vs.get(k), (int, float)) and not isinstance(vs.get(k), bool):
                    extra_parts.append(f"{k} = {vs[k]}")
        extra = "".join(f", {part}" for part in extra_parts)
        year_val = (vs.get("year") if vs and vs.get("year") else None) or c.get("year") or ""
        lines.append(
            f"\t\t[{c['spool_id']}] = {{ host = {c['host']}, media = {q(c['media'])}, "
            f"name = {q(c['name'])}, make = {q(make)}, model = {q(model)}, "
            f"year = {q(year_val)}, game = {q(c['game'])}{extra} }},"
        )
    lines += [
        "\t},",
        "}",
        "",
        "-- Copy each host's vehicleStats entry to its ported ID. Returns false until",
        "-- the game's vehicleStats table exists; call again later in that case.",
        "function ported.register(log)",
        '\tif type(vehicleStats) ~= "table" then',
        "\t\treturn false",
        "\tend",
        "\tfor id, car in pairs(ported.cars) do",
        '\t\tif vehicleStats[id] == nil and type(vehicleStats[car.host]) == "table" then',
        "\t\t\tlocal entry = {}",
        "\t\t\tfor key, value in pairs(vehicleStats[car.host]) do",
        "\t\t\t\tentry[key] = value",
        "\t\t\tend",
        "\t\t\tentry.dsfforzaMedia = car.media",
        "\t\t\tentry.dsfforzaName = car.name",
        '\t\t\tif car.year and car.year ~= "" then entry.Year = car.year end',
        "\t\t\tif car.cylinders then entry.Cylinders = car.cylinders end",
        "\t\t\tif car.drivetrain then entry.Drivetrain = car.drivetrain end",
        "\t\t\tif car.powerImperial then entry.PowerImperial = car.powerImperial end",
        "\t\t\tif car.powerMetric then entry.PowerMetric = car.powerMetric end",
        "\t\t\tif car.torqueImperial then entry.TorqueImperial = car.torqueImperial end",
        "\t\t\tif car.torqueMetric then entry.TorqueMetric = car.torqueMetric end",
        "\t\t\tif car.weightImperial then entry.WeightImperial = car.weightImperial end",
        "\t\t\tif car.weightMetric then entry.WeightMetric = car.weightMetric end",
        "\t\t\tif car.onlineGroup then entry.OnlineGroup = car.onlineGroup end",
        "\t\t\tif car.tier then entry.Tier = car.tier end",
        "\t\t\tif car.price then entry.Price = car.price end",
        "\t\t\tif car.speed then entry.Speed = car.speed end",
        "\t\t\tif car.strength then entry.Strength = car.strength end",
        "\t\t\tif car.drift then entry.Drift = car.drift end",
        "\t\t\tvehicleStats[id] = entry",
        "\t\t\tif log then",
        '\t\t\t\tlog(string.format("vehicleStats[%d] (%s) copied from [%d]", id, car.name, car.host))',
        "\t\t\tend",
        "\t\tend",
        "\tend",
        "\treturn true",
        "end",
        "",
        "return ported",
        "",
    ]
    return "\n".join(lines)


def run_lint(
    out: Path, spool_id: int, dsf: Path, host: int, allow_shared: bool = False, *, plain_glass: bool = False
) -> tuple[bool, str]:
    """upvh.py lint: hierarchy/MODL consistency, UID shape, and (unless
    allow_shared) that the car neither shares a resource or part UID with
    another vehicle nor references one only another vehicle defines."""
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "dsfforza.formats.upvh",
            "lint",
            str(out),
            "--id",
            str(spool_id),
            "--vanilla",
            str(dsf),
            "--source",
            str(host),
        ]
        + (["--allow-shared"] if allow_shared else [])
        + (["--plain-glass"] if plain_glass else []),
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0, (result.stdout + result.stderr).strip()


def host_arg(text: str) -> int | str:
    return "auto" if text.lower() == "auto" else int(text)


def _pick_hosts(
    args, media: str, game: str, folder: Path, gamedb: Path | None, isos, log, *, car=None, dims=None
) -> tuple:
    """(host, sound host or None, report, ForzaInfo) for one car, reading the survey and
    ForzaInfo once across host/sound selection and same-vehicle checks."""
    from dsfforza.build import host_select

    host_free = bool(getattr(args, "host_free", False))
    host, sound = args.host, args.sound_host
    choice: dict
    if host_free and getattr(dims, "middle_axle", None) is not None:
        host_free = False
        choice = {"mode": "forced" if host != "auto" else "auto", "host_free_fallback": "6-wheel vehicle (middle_axle)"}
        log(
            f"{media}: 6-wheel vehicle (dims.middle_axle is set); falling back to legacy host selection "
            "(host-free hierarchy supports 4-wheel cars only)"
        )
    elif host_free and host == "auto":
        host = HOST_FREE_TEMPLATE_ID
        used_fallback_sound = sound is None
        if used_fallback_sound:
            sound = HOST_FREE_SOUND_FALLBACK_ID
        choice = {
            "mode": "host-free",
            "host_free": True,
            "template": HOST_FREE_TEMPLATE_ID,
            **({"sound_fallback": HOST_FREE_SOUND_FALLBACK_ID} if used_fallback_sound else {}),
        }
        log(
            f"{media}: host-free template {HOST_FREE_TEMPLATE_ID} "
            + (f"(fallback VSRT {sound}, " if used_fallback_sound else "(")
            + "skipping per-car host selection)"
        )
    else:
        used_fallback_sound = host_free and sound is None
        if used_fallback_sound:
            sound = HOST_FREE_SOUND_FALLBACK_ID
        choice = {
            "mode": "forced" if host != "auto" else "auto",
            **({"host_free": True} if host_free else {}),
            **({"sound_fallback": HOST_FREE_SOUND_FALLBACK_ID} if used_fallback_sound else {}),
        }
    db = gamedb or extract_gamedb([] if getattr(args, "cache_only", False) else isos, game, args.cache)
    dbs = {game: db} if db else None
    hosts = host_select.survey(args.dsf)
    info = host_select.forza_info(media, dbs, game, folder, car=car, dims=dims)
    if "auto" in (host, sound):
        for mode in ("host", "sound"):
            if (host if mode == "host" else sound) != "auto":
                continue
            ranking = host_select.rank(info, hosts, args.allow_special_hosts, mode)
            if ranking[0].excluded:
                raise SystemExit(f"{media}: no usable host")
            best = ranking[0].id
            if mode == "host":
                host = best
            else:
                sound = best
            choice[mode] = [
                {"id": r.id, "model": r.host["model"], "score": r.score, "reasons": r.reasons} for r in ranking[:3]
            ]
            log(
                f"{media}: {mode} {best} ({ranking[0].host['model']}, score {ranking[0].score:.0f}); "
                + "; ".join(ranking[0].reasons)
            )
            log(f"  {host_select.describe(info)}")
            log("  next: " + ", ".join(f"{r.id} {r.host['model']} {r.score:.0f}" for r in ranking[1:4]))
    # Is the host this very vehicle (same model or a badge twin)? The cockpit uses it.
    host_rec = next((h for h in hosts if h["id"] == host), None)
    same = host_select.same_vehicle(host_rec, info) if host_rec else None
    if same:
        choice["same_vehicle"] = same
        log(f"{media}: host {host} is the same vehicle: {same}")
    return host, sound, choice, info


def pick_hosts(args, media: str, game: str, folder: Path, gamedb: Path | None, isos, log, *, car=None) -> tuple:
    """(host, sound host or None, report) for one car: --host/--sound-host as given,
    or src/dsfforza/build/host_select.py's best vanilla car for "auto"."""
    host, sound, choice, _ = _pick_hosts(args, media, game, folder, gamedb, isos, log, car=car)
    return host, sound, choice


@dataclass
class PreparedCar:
    """One car ready to convert: extracted, loaded, measured, its hosts picked."""

    media: str
    source: Source
    folder: Path
    car: forza2dsf.ForzaCar
    dims: object
    gamedb: Path | None
    host: int
    sound: int | None
    choice: dict
    info: object | None = None
    animation: forza_animation.Source | None = None


class _BorrowedHandle:
    """No-op close wrapper so a shared car zip handle stays open across extraction steps."""

    def close(self) -> None:
        return None


@contextlib.contextmanager
def _shared_car_zip(source: Source):
    """Open `source`'s car zip at most once across all extraction steps."""
    slot: list = [source, None]
    _SHARED_ZIP_STACK.append(slot)
    try:
        yield
    finally:
        _SHARED_ZIP_STACK.pop()
        if slot[1] is not None:
            slot[1][0].close()


def _resolve_gamedb(source: Source, isos: list[Path], cache: Path, *, cache_only: bool = False) -> Path | None:
    """Resolve `source`'s gamedb: `fm4_dlc.for_source` with ISOs/packs, else cached gamedb."""
    if cache_only:
        return cached_gamedb(source.game, cache, dlc=source.dlc)
    from dsfforza.build import fm4_dlc

    return fm4_dlc.for_source(source, isos, cache)


def prepare_car(args, source: Source, media: str, isos, log=print) -> PreparedCar:
    """Extract the car's files (cached), load and measure it (MAXData.xml, else the
    game's gamedb.slt), get the gamedb for the cockpit eye point and the handling,
    and pick its hosts. Shared by main and every port_batch worker."""
    # Wheelbase and its midpoint (car_dims), stock wheel resolution (extract_wheel ->
    # Data_Car.StockWheelID), stock part selection (load_car -> vanilla_sections),
    # the cockpit eye point and the handling: the disc gamedb for a disc car, FM4's with the DLC
    # packs' rows for a DLC car (fm4_dlc).
    cache_only = bool(getattr(args, "cache_only", False)) or (not isos and not _has_live_source(source))
    active_isos = [] if cache_only else isos
    gamedb = _resolve_gamedb(source, active_isos, args.cache, cache_only=cache_only)
    co_kw = {"cache_only": True} if cache_only else {}
    zip_ctx = contextlib.nullcontext() if cache_only else _shared_car_zip(source)
    with zip_ctx:
        folder = extract_car(source, media, args.cache, log, gamedb=gamedb, **co_kw)
        animation = extract_animation(source, folder, log, **co_kw) if args.damage else None
        # rim textures (forza_materials.WHEEL), and the wheel for cars whose main carbin has none
        extract_wheel(source, media, args.cache, log, gamedb=gamedb, **co_kw)
        extract_brakes(source, media, args.cache, log, **co_kw)  # brake rotors behind the spokes
        extract_colour_settings(source, media, args.cache, log, **co_kw)  # per-colour paint (paint.colour_settings)
        has_dash = not args.no_cockpit and bool(extract_dash(source, media, args.cache, log, **co_kw))
        if not args.no_cockpit:
            extract_wood(source, media, folder, log, **co_kw)
    if has_dash:  # cockpit digital displays
        extract_dash_media(active_isos, source.game, args.cache)
    car = forza2dsf.load_car(folder, media, gamedb=gamedb)
    extract_trim_media(active_isos, source.game, args.cache)
    # Shared.zip textures.xml gives Badge2Sampler its own race texture.
    # Extract on demand so older caches need no roster-wide invalidation.
    if any(sub.material.lower() == "badge2" for section in car.body for sub in section.subsections):
        _extract_stamped(
            folder,
            "badge2_source.json",
            {"path": source.path},
            lambda: open_car_zip(source),
            lambda rel, _written: (folder / "badge2.xds", "badge2.xds") if rel.lower() == "badge2.xds" else None,
            fallback_files=lambda: ["badge2.xds"] if (folder / "badge2.xds").is_file() else [],
            **co_kw,
        )
    dims = forza2dsf.car_dims(car, gamedb)
    host, sound, choice, info = _pick_hosts(
        args, media, source.game, folder, gamedb, active_isos, log, car=car, dims=dims
    )
    return PreparedCar(media, source, folder, car, dims, gamedb, host, sound, choice, info=info, animation=animation)


def convert_car(
    stream,
    entries,
    prep: PreparedCar,
    spool_id: int,
    args,
    nonr_limit,
    mdxn_max,
    names: dict[int, str],
    isos,
    log=print,
) -> tuple[list, dict]:
    """The Forza sound plan and build_car for one prepared car under spool_id.
    Returns the three VEHC entries (not yet registered) and the report. Shared by
    main and every port_batch worker."""
    host, sound = prep.host, prep.sound
    log(
        f"--- {prep.media} ({prep.source.game}, {prep.source.where}) -> spool ID {spool_id}, host {host} "
        f"({names[host]})" + (f", sound from {sound} ({names[sound]})" if sound not in (None, host) else "")
    )
    cache_only = bool(getattr(args, "cache_only", False))
    sound_isos = [] if cache_only else isos
    # With no ISOs the package is just the source.json identity for the cached mount.
    sound_package = prep.source.package if prep.source.dlc else ""
    plan, plan_report = forza_sound_plan(
        args,
        stream,
        entries,
        prep.media,
        prep.source.game,
        prep.folder,
        prep.gamedb,
        sound_isos,
        args.sound_host if isinstance(args.sound_host, int) else None,
        log,
        package=sound_package,
        info=prep.info,
    )
    car = prep.car
    if prep.source.game == "FM4" and not args.lods:
        from dsfforza.convert.forza2dsf.lamp_lods import traffic_lamps

        available = {sub.lod for s in car.body for sub in s.subsections if sub.lod > 0}
        car = traffic_lamps(car, set(clamp_lods(FULL_LADDER[0], available).values()), log)
    clones, report = build_car(
        stream,
        entries,
        host,
        spool_id,
        car,
        prep.dims,
        args,
        nonr_limit,
        mdxn_max,
        log,
        prep.gamedb,
        sound,
        plan,
        plan_report,
        same_vehicle=prep.choice.get("same_vehicle"),
        animation=prep.animation,
        game=prep.source.game,
        info=prep.info,
    )
    report["host_choice"] = prep.choice
    return clones, report


def _resolve_host_free(args: argparse.Namespace) -> None:
    """Resolve `args.host_free` from `--host-free`, `--legacy-host`, and `--host`.

    Default is host-free (`True`). `--legacy-host` disables it (`False`). An explicit
    `--host <id>` (not `"auto"`) implies legacy donor mode (`False`) unless `--host-free`
    was also passed explicitly (`True`, running host-free against template `<id>`).
    """
    explicit_hf = getattr(args, "_host_free_explicit", None)
    if getattr(args, "legacy_host", False):
        args.host_free = False
    elif explicit_hf is True:
        args.host_free = True
    elif getattr(args, "host", "auto") != "auto":
        args.host_free = False
    else:
        args.host_free = True


class _PortCarParser(argparse.ArgumentParser):
    """ArgumentParser subclass that resolves `host_free` from `--host-free`/`--legacy-host`/`--host`."""

    def parse_known_args(self, args=None, namespace=None):
        ns, rest = super().parse_known_args(args, namespace)
        _resolve_host_free(ns)
        return ns, rest


def build_parser() -> argparse.ArgumentParser:
    """port_car's options (port_batch parses its --port options with it too)."""
    parser = _PortCarParser(
        description=__doc__.splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Details: this file's docstring and docs/DEVELOPMENT.md.",
    )
    parser.add_argument("--dsf", type=Path, required=True, help="vanilla Install/dngvehicles.sp (only read)")
    parser.add_argument("--out", type=Path, required=True, help="archive to write")
    parser.add_argument(
        "--car",
        action="append",
        required=True,
        metavar="NAME[@fh1|@fm4]",
        help="Forza media name, e.g. NIS_370Z_10; repeat for several cars",
    )
    parser.add_argument(
        "--host",
        type=host_arg,
        default="auto",
        help=f"vanilla vehicle to build on: auto (default: host-free template {HOST_FREE_TEMPLATE_ID} "
        "Desanne, or per-car host_select.py with --legacy-host) or a base spool ID (implies legacy "
        "donor mode unless paired with --host-free)",
    )
    parser.add_argument(
        "--sound-host",
        type=host_arg,
        help="take the engine sound (NONR/VSRT) from this vanilla car instead of the host: "
        "a base spool ID, or auto (best engine match); default: the host's (untested in game)",
    )
    parser.add_argument(
        "--no-forza-sound",
        action="store_true",
        help="keep the host's (or --sound-host's) engine sound; default: the car's own Forza "
        "engine loops in a vanilla template bank (src/dsfforza/convert/engine_sound.py; untested in game)",
    )
    parser.add_argument(
        "--forza-sound-dir",
        type=Path,
        help="where each car's sound previews go (<dir>/<media>/sweep_new.wav ...; implies --sound-previews; "
        "default <out>-sound next to the archive when --sound-previews is set)",
    )
    parser.add_argument(
        "--sound-previews",
        action="store_true",
        help="render and write offline engine-sound preview WAVs (sweep_new.wav, sweep_template.wav, wav/)",
    )
    parser.add_argument(
        "--allow-special-hosts",
        action="store_true",
        help="with --host auto: also consider cop, taxi, emergency and other special entries",
    )
    parser.add_argument("--first-id", type=int, default=304, help="first base spool ID to try (default 304)")
    parser.add_argument(
        "--iso", type=Path, action="append", help="Forza disc images, any file names (default: assets/*.iso)"
    )
    parser.add_argument("--cache", type=Path, default=REPO / "out" / "cache", help="extraction cache")
    parser.add_argument(
        "--root-limit",
        type=int,
        default=ENTRY_LIMIT,
        help=f"root entries allowed in the output archive (default {ENTRY_LIMIT}, the vanilla "
        "reader); more needs dsfcars.asi with [archive] enabled",
    )
    parser.add_argument(
        "--vehicle-buffer",
        action="store_true",
        help="allow 32 MiB reads and 2K atlases with dsfcars.asi archive.vehicle_buffer_v2. "
        "Oversized merged archives require [archive] vehicle_archive and must be staged separately",
    )
    parser.add_argument(
        "--mdxn-limit",
        type=lambda text: int(text, 0),
        help="set the per-kind MDXN budget, at least the vanilla maximum. "
        "The final rounded VEHC read must also fit the selected buffer",
    )
    parser.add_argument(
        "--lods",
        help="exact full entry DSF mask:Forza LOD pairs, disabling fallback and lamp substitutions "
        f"(default: try {' then '.join(FULL_LADDER)})",
    )
    parser.add_argument(
        "--exterior-lod",
        type=int,
        help="Forza LOD for the clean exterior; disables the fallback (default: 1, then 2, 3, 4)",
    )
    parser.add_argument(
        "--textures",
        choices=("replace", "none"),
        default="replace",
        help="replace: the car's atlases in the host's chassis texture (default)",
    )
    parser.add_argument(
        "--share-host-uids",
        action="store_true",
        help="keep the host's resource UIDs (the older single-car layout; textured "
        "cars then clash with the host and each other when loaded together)",
    )
    parser.add_argument("--vehc-name", help="VEHC display class for the clones (default: the media name)")
    parser.add_argument("--manifest", type=Path, help="default: <out>.json")
    parser.add_argument("--lua", type=Path, help="default: <out>.lua")
    parser.add_argument(
        "--install-lua",
        action="store_true",
        help="also write the Lua to tools/game/lua/dsfcars/ported.lua for the test harness",
    )
    parser.add_argument("--no-lint", action="store_true")
    parser.add_argument(
        "--damage",
        nargs="?",
        const="hull",
        choices=("panels", "hull"),
        help="vanilla-like damage (src/dsfforza/convert/damage/): body on the host's panels, crush "
        "targets, panel parts, hinges moved, and (default, 'hull') the root collision hull mapped "
        "onto the Forza body; 'panels' keeps the host's hull",
    )
    parser.add_argument(
        "--glass-links",
        action="store_true",
        help="bind windscreen/rear-window glass to the host's glass-panel records, like vanilla "
        "glass (default: the chassis; untested in game)",
    )
    parser.add_argument(
        "--no-plates",
        action="store_true",
        help="no licence plates (default: the vanilla DSF plate on the Forza car's plate "
        "recess at each end the host has one, src/dsfforza/convert/plates.py; untested in game)",
    )
    parser.add_argument(
        "--no-exhaust",
        action="store_true",
        help="keep the host's exhaust markers (default: moved onto the Forza tailpipes, "
        "src/dsfforza/convert/exhaust.py)",
    )
    parser.add_argument(
        "--handling",
        choices=("dsf", "forza"),
        default="dsf",
        help="dsf (default): the host's VO3D moved by Reflections' fleet rules "
        "(src/dsfforza/build/handling_dsf.py); forza: Forza-derived values (src/dsfforza/build/handling.py)",
    )
    parser.add_argument(
        "--no-handling",
        action="store_true",
        help="keep the host's VO3D handling (default: build it from the Forza "
        "gamedb.slt, src/dsfforza/build/handling.py; untested in game)",
    )
    parser.add_argument(
        "--no-cockpit",
        action="store_true",
        help="keep the host's interior entry, steering hinge and head camera "
        "(default: rebuild them from <car>_cockpit.carbin, src/dsfforza/convert/cockpit/)",
    )
    parser.add_argument(
        "--no-chase-cabin",
        action="store_true",
        help="the clean exterior keeps the main carbin's LOD-1 cabin (default: the cockpit carbin's "
        "cabin, Forza's LOD 0, on the interior entry's materials; src/dsfforza/convert/cockpit/chase.py)",
    )
    parser.add_argument(
        "--no-settle",
        action="store_true",
        help="leave the hubs on Forza's static pose (default: lower them by the wheel offset the "
        "engine draws at rest, forza2dsf.settle_wheels, research/wheels.md 'Wheel clearance')",
    )
    parser.add_argument(
        "--no-rear-wheel-part",
        action="store_true",
        help="on a host with one wheel part for both axles, draw the rear wheels at the front "
        "tyre's size (default: a rear copy of the part when the tyres differ, "
        "forza2dsf.split_rear_wheel, research/wheels.md 'Rear wheel parts')",
    )
    parser.add_argument(
        "--no-wheel-blur",
        action="store_true",
        help="no speed-blur disc on the wheels (default: one that fades in as they spin, "
        "forza2dsf.wheel_blur_section, research/wheels.md 'Speed blur')",
    )
    parser.add_argument("--no-brake-calipers", action="store_true", help="omit non-spinning stock brake calipers")
    parser.add_argument(
        "--no-brake-rotors",
        action="store_true",
        help="no brake rotors behind the spokes (default: Forza's front and rear rotor in the "
        "wheel parts, forza2dsf.brake_rotor_section, research/wheels.md 'Brake rotors')",
    )
    parser.add_argument(
        "--host-free-hierarchy",
        action="store_true",
        help="generate the UPVH and MODL skeleton from Forza geometry + 266 Desanne schema "
        "(src/dsfforza/convert/damage/hierarchy_gen.py, #903); enabled automatically by default "
        "host-free mode, or opt-in on top of --legacy-host",
    )
    parser.add_argument(
        "--cache-only",
        action="store_true",
        help="build strictly from already-extracted out/cache and out/db without reading Forza disc images or DLC packs",
    )
    hf_group = parser.add_mutually_exclusive_group()
    hf_group.add_argument(
        "--host-free",
        dest="_host_free_explicit",
        action="store_true",
        default=None,
        help=f"single-template host-free build against {HOST_FREE_TEMPLATE_ID} Desanne with "
        f"fallback VSRT {HOST_FREE_SOUND_FALLBACK_ID} (default when --host is auto; pass alongside "
        "--host ID to run host-free against template ID; #903)",
    )
    hf_group.add_argument(
        "--legacy-host",
        action="store_true",
        help="opt out of host-free mode and use per-car vanilla host selection (host_select.py) "
        "with donor hierarchy, plates, crush/UV1, VSCT, vehicleStats, and VO3D",
    )
    return parser


def _load_roster_for_main(args) -> tuple[list[Path], dict]:
    """Load `(isos, cars)` for `port_car.main`, falling back to `scan_cache` when no ISOs exist."""
    if getattr(args, "cache_only", False):
        from dsfforza.build import fm4_dlc

        fm4_dlc.disable()
        cars = scan_cache(args.cache)
        if not cars:
            raise SystemExit(f"no cached cars in {args.cache} (extract from Forza disc images first)")
        return [], cars
    isos = args.iso or default_images()
    if not isos:
        cached = scan_cache(args.cache)
        if cached:
            from dsfforza.build import fm4_dlc

            args.cache_only = True
            fm4_dlc.disable()
            return [], cached
    cars, _ = roster(isos)
    return isos, cars


def main(argv: list[str] | None = None) -> None:
    gentle.set_idle()
    gentle.apply()  # out/gentle: Idle job object + 2-worker cap (src/dsfforza/build/gentle.py)
    args = build_parser().parse_args(argv)
    args.dsf = game_paths.vanilla(args.dsf)  # the original when a dsfforza install replaced it

    if args.out.resolve() == args.dsf.resolve():
        raise SystemExit("refusing to overwrite the vanilla archive")
    if args.forza_sound_dir is not None:
        args.sound_previews = True
    elif args.sound_previews:
        args.forza_sound_dir = args.out.with_name(args.out.stem + "-sound")
    if args.share_host_uids and len(args.car) > 1 and args.textures != "none":
        print("warning: --share-host-uids with several textured cars: they share one texture UID", file=sys.stderr)
    _accel.warn_if_unavailable()
    requests = [parse_car(c) for c in args.car]
    if len({r.media.lower() for r in requests}) != len(requests):
        raise SystemExit("the same car is listed twice")
    log = print
    isos, cars = _load_roster_for_main(args)
    picked = []
    for request in requests:
        rcar, source = pick_source(cars, request)
        picked.append((rcar, prepare_car(args, source, rcar.name, isos, log)))

    args.out.parent.mkdir(parents=True, exist_ok=True)
    temp = args.out.with_name(args.out.name + ".tmp")
    manifest = {
        "archive": str(args.out),
        "vanilla": str(args.dsf),
        "host": HOST_FREE_TEMPLATE_ID if args.host_free and args.host == "auto" else args.host,
        **({"host_free": True} if args.host_free else {}),
        "sound_host": args.sound_host,
        "created": datetime.datetime.now().isoformat(timespec="seconds"),
        "textures": args.textures,
        "renewed_uids": not args.share_host_uids,
        "cockpit": not args.no_cockpit,
        "cars": [],
    }
    with args.dsf.open("rb") as stream:
        root = read_chunk(stream, 0)
        entries = root.entries
        nonr_limit, mdxn_max = build_limits(stream, entries, args)
        manifest["limits"] = {
            "read": read_capacity(args),
            "nonr": {str(k): v for k, v in nonr_limit.items()},
            "mdxn": {str(k): v for k, v in mdxn_max.items()},
        }
        names = {s: entries[i].name for s, i, k in clone_vehicle.sslp_records(stream, entries) if k == 0}
        taken = clone_vehicle.taken_ids(stream, entries)
        next_id = args.first_id
        built = []
        for rcar, prep in picked:
            while next_id in taken:
                next_id += 1
            if next_id >= 1000:
                raise SystemExit("no free base spool ID below 1000")
            spool_id = next_id
            taken.add(spool_id)
            clones, report = convert_car(stream, entries, prep, spool_id, args, nonr_limit, mdxn_max, names, isos, log)
            built.append((rcar, prep, spool_id, clones, report))
        for rcar, prep, spool_id, clones, report in built:
            clone_vehicle.register_clones(
                stream,
                entries,
                clones,
                prep.host,
                spool_id,
                vsct=vsct_spec_from_dict(report.get("vsct")),
            )
            manifest["cars"].append(
                car_entry(
                    rcar.name,
                    rcar.year,
                    rcar.games,
                    prep.source,
                    args.cache,
                    spool_id,
                    prep.host,
                    names[prep.host],
                    report,
                    isos=isos,
                )
            )
        # Root indices shift as clones are inserted; look them up once all are in.
        records = {s: i for s, i, _ in clone_vehicle.sslp_records(stream, entries)}
        for c in manifest["cars"]:
            c["vehc"] = [records[c["spool_id"] + k] for k in clone_vehicle.KIND_OFFSETS]
        root_limit = getattr(args, "root_limit", None) or ENTRY_LIMIT
        if len(entries) > root_limit:
            raise SystemExit(
                f"{len(entries)} root entries (> {root_limit}; --root-limit, needs dsfcars.asi "
                f"[archive] above {ENTRY_LIMIT})"
            )
        _check_merge_clashes(stream, entries, manifest["cars"], args.dsf, share_host_uids=args.share_host_uids)
        try:
            with temp.open("wb") as out:
                memo = {}
                version = vehicle_spool.output_version(entries, memo, merged=True)
                if version == vehicle_spool.EXTENDED_VERSION:
                    log(vehicle_spool.STAGING_NOTICE)
                write_chunk(out, stream, entries, version, memo)
        except BaseException:
            temp.unlink(missing_ok=True)  # no partial archive copy left behind
            raise
    Path(temp).replace(args.out)
    log(f"wrote {args.out} ({args.out.stat().st_size:#x} bytes), {len(manifest['cars'])} cars")

    from dsfforza.build import port_batch

    failed = 0
    for c in manifest["cars"]:
        if args.no_lint:
            break
        ok, text = run_lint(
            args.out,
            c["spool_id"],
            args.dsf,
            c["host"],
            args.share_host_uids,
            plain_glass=port_batch.plain_glass(c),
        )
        c["lint"] = "ok" if ok else text
        failed += not ok
        log(f"lint {c['spool_id']} {c['media']}: {'ok' if ok else 'FAILED'}")
        if not ok:
            log(text)
    manifest["probe_ids"] = [c["spool_id"] for c in manifest["cars"]]

    manifest_path = args.manifest or args.out.with_suffix(".json")
    manifest_path.write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    lua = lua_snippet(manifest)
    lua_path = args.lua or args.out.with_suffix(".lua")
    lua_path.write_text(lua, encoding="utf-8", newline="\n")
    if args.install_lua:
        (REPO / "tools" / "game" / "lua" / "dsfcars" / "ported.lua").write_text(lua, encoding="utf-8", newline="\n")
    log(f"wrote {manifest_path} and {lua_path}")
    for c in manifest["cars"]:
        log(
            f"  {c['spool_id']}  {c['media']:28} {c['game']}  host {c['host']}  full LOD {c['lods']['full']} "
            f"exterior LOD {c['lods']['exterior']}  placement {c['placement']['source']}"
            + (f"  cockpit eye {c['cockpit']['eye']}" if "cockpit" in c else "  host interior")
            + ("  forza sound" if c.get("forza_sound", {}).get("ok") else "  host sound")
        )
    if failed:
        raise SystemExit(f"{failed} car(s) failed lint")


if __name__ == "__main__":
    sys.exit(main())
