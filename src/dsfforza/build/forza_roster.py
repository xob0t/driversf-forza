"""List every car in the user's Forza discs (FH1, FM4 disc 1 and 2), deduplicated by media name.

Sources scanned, all read in place (nothing is extracted):

  * loose car zips on a disc: media/cars/<NAME>.zip (FH1, FM4 disc 1);
  * FM4 disc 2 car packs: STFS (PIRS) packages under content/, each holding
    Media/DLCZips/000N_pri_65.zip, whose media/cars/<NAME>/ folders are cars;
  * FM4 DLC packs (downloaded LIVE packages, files anywhere under assets/), laid out like the
    disc 2 packs, when given (`roster(..., packages=)`, --dlc). The build passes the packs it
    uses (port_batch.load_roster, src/dsfforza/build/fm4_dlc.py).

Each image is identified by its content, never by its file name (`identify`): default.xex's
title ID (4D530910 = FM4, 4D5309C9 = FH1) and disc number, cached per process by path, size
and modification time. An image that isn't a Forza disc is skipped with a note. `game_discs`
and `discs_of` give the other tools "the FH1 disc", "FM4 disc 1" or "the FM4 discs" out of
the build's images (assets/*.iso or --iso, any names); a game without its disc is simply
absent, and its cars are skipped. A
zip or folder counts as a car if it holds a main carbin (<name>.carbin), and
as an Autovista model if it only has <name>_s_lod0.carbin. Everything else
(Shared.zip, Driver.zip, AppearancePresets.zip) is listed with --all. The
model year comes from each game's Media/db/gamedb.slt (SQLite, Data_Car), a DLC car's from its
own pack's gamedb patch (media/db/patch/<N>_merge.slt, `pack_info`).

A DLC package is identified by its STFS header, never by its name (`identify_package`): magic
LIVE/CON/PIRS, title ID 4D530910 (FM4) and content type 2 (marketplace content). Where a car
is in several sources, `choose_source` picks one by its files (research/forza-sources.md,
"FM4 DLC packs").

    uv run dsff forza_roster [iso ...] [--tsv out.tsv] [--all] [--dlc [DIR]]

With no ISOs given, every *.iso in assets/ is used.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import fnmatch
import hashlib
import json
import os
import sqlite3
import struct
import sys
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from dsfforza import REPO
from dsfforza.formats import forza_strings
from dsfforza.formats.forzazip import ForzaZip
from dsfforza.formats.stfs import MAGICS, Stfs, StfsError, in_image
from dsfforza.formats.xiso import XIso

TITLES = {0x4D530910: "FM4", 0x4D5309C9: "FH1"}
XEX_EXECUTION_INFO = 0x00040006
# DLC packages read as car sources: FM4's (the 16 surveyed packs, research/forza-sources.md,
# "FM4 DLC packs"). FH1's packs aren't surveyed.
DLC_TITLES = {0x4D530910: "FM4"}
MARKETPLACE_CONTENT = 0x00000002  # STFS header 0x344 of a downloaded add-on (all 16 FM4 packs)


@dataclass
class Source:
    game: str
    where: str  # e.g. "FM4 disc 1", "FM4 disc 2 / 1950-2000 Model Year Car Pack"
    path: str  # path of the zip or folder
    size: int  # bytes as stored (compressed)
    files: int
    kind: str  # car | autovista | placeholder | other
    iso: str = ""  # disc image the source is on; "" for a DLC package file
    # STFS package: its path on the disc (disc 2 car packs), or the package file itself when
    # iso is "" (DLC); "" for a loose car zip on a disc
    package: str = ""
    # Player-selectable car per Data_Car (FH1 default.xex 0x8202796d/0x82043ee8/0x82046eae:
    # IsDrivable=1 AND IsSelectable=1; FM4 default.xex 0x82066787: IsDrivable=1). False on
    # FH1's 18 AI-traffic stub cars (and 4 FH1-only showcase/IE variants).
    playable: bool = True

    @property
    def dlc(self) -> bool:
        """A downloaded pack's car (its package is a file of its own, not on a disc)."""
        return bool(self.package) and not self.iso


def open_package(source: Source):
    """(handle to close, Stfs) of a pack car's package: on its disc image, or a DLC file."""
    if source.iso:
        image = XIso(source.iso)
        try:
            return image, in_image(image, image.find(source.package))
        except Exception:
            image.close()
            raise
    stream = Path(source.package).open("rb")  # noqa: SIM115 - the caller closes it
    try:
        return stream, Stfs(stream)
    except Exception:
        stream.close()
        raise


@dataclass
class Car:
    name: str
    sources: list[Source] = field(default_factory=list)
    year: int | None = None

    @property
    def games(self) -> str:
        return ",".join(sorted({s.game for s in self.sources}, reverse=True))

    @property
    def kind(self) -> str:
        kinds = {s.kind for s in self.sources}
        for k in ("car", "autovista", "placeholder", "other"):
            if k in kinds:
                return k
        return "?"


def xex_title(image: XIso) -> tuple[int, int, int]:
    """(title_id, disc_number, disc_count) from default.xex's execution info."""
    head = image.read(image.find("default.xex"), 0, 0x10000)
    if head[:4] != b"XEX2":
        raise ValueError("default.xex is not XEX2")
    for i in range(struct.unpack_from(">I", head, 0x14)[0]):
        key, value = struct.unpack_from(">II", head, 0x18 + i * 8)
        if key == XEX_EXECUTION_INFO:
            title = struct.unpack_from(">I", head, value + 12)[0]
            return title, head[value + 18], head[value + 19]
    raise ValueError("no execution info in default.xex")


def classify(name: str, files: list[str]) -> str:
    """Kind of a car archive from its file names (relative, any case)."""
    stem = name.lower()
    carbins = {Path(f).name.lower() for f in files if f.lower().endswith(".carbin")}
    if stem.startswith("nul_car"):
        return "placeholder"
    if f"{stem}.carbin" in carbins:
        return "car"
    if any(c.endswith("_s_lod0.carbin") for c in carbins):
        return "autovista"
    if any(
        not c.startswith("stripped_")
        and "_" in c
        and not any(t in c for t in ("_lod0", "_cockpit", "caliper", "rotor"))
        for c in carbins
    ):
        return "car"  # main carbin named differently from the zip
    return "other"


def _read_gamedb_cars(db: sqlite3.Connection) -> tuple[dict[str, int], dict[str, bool]]:
    """(model years, player-selectable flags) keyed by lower-case MediaName from Data_Car.

    FH1's engine filters player-selectable cars by `IsDrivable=1 AND IsSelectable=1`
    (FH1 default.xex 0x8202796d, 0x82043ee8, 0x82046eae, 0x8205aaf5); its 18 AI-traffic
    stub cars all have `IsSelectable=0`. FM4 has `IsDrivable` only (FM4 default.xex
    0x82066787); all drivable cars have `IsDrivable=1` (research/forza-sources.md,
    "FH1 AI-traffic stubs").
    """
    if not _has_table(db, "Data_Car"):
        return {}, {}
    cols = {row[1].lower(): row[1] for row in db.execute("PRAGMA table_info(Data_Car)")}
    if "medianame" not in cols:
        return {}, {}
    year_col = cols.get("year")
    flag_cols = [cols[c] for c in ("isdrivable", "isselectable") if c in cols]
    select_cols = [cols["medianame"], year_col or "NULL", *flag_cols]
    years: dict[str, int] = {}
    playable: dict[str, bool] = {}
    for row in db.execute(f"SELECT {', '.join(select_cols)} FROM Data_Car"):
        media = row[0]
        if not media:
            continue
        key = str(media).lower()
        if year_col and row[1] is not None:
            years[key] = row[1]
        if flag_cols:
            playable[key] = all(bool(v) for v in row[2:] if v is not None)
    return years, playable


def read_stock_wheels(db: sqlite3.Connection) -> dict[str, str]:
    """{car MediaName lower: List_Wheels.MediaName} from Data_Car JOIN List_Wheels.

    Both FH1 (default.xex 0x82009a10 / 0x8200b110) and FM4 (default.xex 0x8200afb0 /
    0x8200c598) resolve a car's stock wheel archive via `Data_Car.StockWheelID =
    List_Wheels.Id` -> `List_Wheels.MediaName` (research/forza-sources.md,
    "Stock wheel archives").
    """
    if not (_has_table(db, "Data_Car") and _has_table(db, "List_Wheels")):
        return {}
    car_cols = {row[1].lower(): row[1] for row in db.execute("PRAGMA table_info(Data_Car)")}
    wheel_cols = {row[1].lower(): row[1] for row in db.execute("PRAGMA table_info(List_Wheels)")}
    if not ({"medianame", "stockwheelid"} <= car_cols.keys() and {"id", "medianame"} <= wheel_cols.keys()):
        return {}
    query = (
        f'SELECT c."{car_cols["medianame"]}", w."{wheel_cols["medianame"]}" '
        f'FROM Data_Car c JOIN List_Wheels w ON c."{car_cols["stockwheelid"]}" = w."{wheel_cols["id"]}"'
    )
    return {
        str(car_media).lower(): str(wheel_media)
        for car_media, wheel_media in db.execute(query)
        if car_media and wheel_media
    }


def car_db_info(image: XIso) -> tuple[dict[str, int], dict[str, bool]]:
    """(model years, player-selectable flags) from a disc's Media/db/gamedb.slt Data_Car."""
    for path in ("Media/db/gamedb.slt", "media/db/gamedb.slt"):
        try:
            entry = image.find(path)
        except KeyError:
            continue
        db = sqlite3.connect(":memory:")
        try:
            db.deserialize(image.read(entry))
            return _read_gamedb_cars(db)
        except sqlite3.DatabaseError:
            continue
        finally:
            db.close()
    return {}, {}


def model_years(image: XIso) -> dict[str, int]:
    return car_db_info(image)[0]


def scan_disc_zips(image: XIso, game: str, where: str) -> list[Source]:
    sources = []
    for entry in image.files():
        parts = entry.path.split("/")
        if (
            entry.is_dir
            or len(parts) != 3
            or parts[0].lower() != "media"
            or parts[1].lower() != "cars"
            or not parts[2].lower().endswith(".zip")
        ):
            continue
        name = parts[2][:-4]
        with zipfile.ZipFile(image.open(entry)) as archive:
            files = archive.namelist()
        src = Source(game, where, entry.path, entry.size, len(files), classify(name, files))
        src._file_names = frozenset(n.replace("\\", "/").lower() for n in files if not n.endswith("/"))
        sources.append(src)
    return sources


def scan_packages(image: XIso, game: str, where: str) -> list[Source]:
    sources = []
    for entry in image.files():
        if entry.is_dir or not entry.path.lower().startswith("content/") or entry.size < 0x1000:
            continue
        if image.read(entry, 0, 4) not in MAGICS:
            continue
        try:
            package = in_image(image, entry)
        except StfsError as error:
            print(f"warning: {entry.path}: {error}", file=sys.stderr)
            continue
        label = f"{where} / {package.display_name or entry.path.rsplit('/', 1)[-1]}"
        sources += package_sources(package, game, label, entry.path)
    return sources


def package_sources(package: Stfs, game: str, where: str, path: str) -> list[Source]:
    """The cars of a car pack (disc 2's or a DLC one): the media/cars/<NAME>/ folders of its
    Media/DLCZips/*.zip. `path`: the package's path on its disc, or the DLC file."""
    sources = []
    for inner in package.files():
        if inner.is_dir or not fnmatch.fnmatch(inner.path.lower(), "media/dlczips/*.zip"):
            continue
        with zipfile.ZipFile(package.open(inner)) as archive:
            groups: dict[str, list[zipfile.ZipInfo]] = defaultdict(list)
            for info in archive.infolist():
                p = info.filename.split("/")
                if len(p) >= 4 and p[0].lower() == "media" and p[1].lower() == "cars":
                    groups[p[2]].append(info)
        for name, infos in groups.items():
            files = ["/".join(i.filename.split("/")[3:]) for i in infos]
            src = Source(
                game,
                where,
                f"{inner.path}::media/cars/{name}/",
                sum(i.compress_size for i in infos),
                len(infos),
                classify(name, files),
                package=path,
            )
            src._file_names = frozenset(n.replace("\\", "/").lower() for n in files if n and not n.endswith("/"))
            sources.append(src)
    return sources


# --- DLC packages ------------------------------------------------------------------------


@dataclass(frozen=True)
class Package:
    """A downloaded content package, from its STFS header."""

    path: Path
    game: str | None = None  # "FM4"; None: not a car pack we read (error says why)
    name: str = ""  # the header's display name ("Porsche Expansion Pack")
    title_id: int = 0
    content_type: int = 0
    error: str = ""

    @property
    def where(self) -> str:
        """ "FM4 DLC / Porsche Expansion Pack", or why the package isn't read."""
        if self.game is None:
            return f"not an FM4 DLC package ({self.error})"
        return f"{self.game} DLC / {self.name or self.path.name}"


_PACKAGES: dict[str, tuple[int, int, Package | None]] = {}


def _read_package(path: Path) -> Package | None:
    with path.open("rb") as stream:
        if stream.read(4) not in MAGICS:
            return None
        stream.seek(0)
        try:
            package = Stfs(stream)
        except (StfsError, struct.error) as error:
            return Package(path, error=f"unreadable STFS package: {error}")
    game = DLC_TITLES.get(package.title_id)
    if game is None:
        error = f"title ID {package.title_id:08X}"
    elif package.content_type != MARKETPLACE_CONTENT:
        error = f"content type {package.content_type:#x}, not marketplace content"
    else:
        error = ""
    return Package(path, None if error else game, package.display_name, package.title_id, package.content_type, error)


def identify_package(path: str | Path) -> Package | None:
    """What a file is, from its STFS header, whatever it is called: None if it isn't an STFS
    package (a disc image, a text file), else a Package (game None when it belongs to another
    title or isn't marketplace content). Cached by path, size and modification time."""
    path = Path(path)
    try:
        st = path.stat()
    except OSError:
        return None
    key = os.path.normcase(path.resolve())
    hit = _PACKAGES.get(key)
    if hit and hit[:2] == (st.st_size, st.st_mtime_ns):
        return dataclasses.replace(hit[2], path=path) if hit[2] else None
    try:
        found = _read_package(path)
    except OSError:
        return None
    _PACKAGES[key] = (st.st_size, st.st_mtime_ns, found)
    return found


def default_dlc_root() -> Path:
    """Where DLC packages are looked for: assets/, in any folders and under any file names."""
    return REPO / "assets"


def dlc_packages(root: Path | None = None) -> list[Package]:
    """Every STFS package under `root` (a folder, searched recursively, or one file; default
    assets/), by its header. Disc images (*.iso) are identify()'s. Packages that aren't FM4 DLC
    are included with game None, so a summary can say why they are skipped."""
    root = Path(root) if root is not None else default_dlc_root()
    if root.is_file():
        files = [root]
    elif root.is_dir():
        files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() != ".iso")
    else:
        files = []
    return [found for p in files if (found := identify_package(p)) is not None]


def package_summary(packages: list[Package]) -> tuple[list[str], list[str]]:
    """(the FM4 DLC packs' display names; notes: packages that aren't read, a second copy of
    a pack)."""
    found, notes, seen = [], [], {}
    for p in packages:
        if p.game is None:
            notes.append(f"{p.path.name} is {p.where}; skipped")
        elif (p.game, p.name) in seen:
            notes.append(f"{p.path.name} is {p.where} again (also {seen[p.game, p.name].name}); skipped")
        else:
            seen[p.game, p.name] = p.path
            found.append(p.name or p.path.name)
    return found, notes


def unique_packages(packages: list[Package]) -> list[Package]:
    """The FM4 DLC packages of `packages`, one per pack (the first of two copies)."""
    out, seen = [], set()
    for p in packages:
        if p.game is not None and (p.game, p.name) not in seen:
            seen.add((p.game, p.name))
            out.append(p)
    return out


def source_files(source: Source) -> set[str]:
    """The files of a car source (its zip, or its folder in a pack), relative and lower case;
    only the zip directories are read."""
    cached = getattr(source, "_file_names", None)
    if cached is not None:
        return set(cached)
    if source.package:
        handle, package = open_package(source)
        inner, folder = source.path.split("::", 1)
        opened = package.open(inner)
    else:
        handle = XIso(source.iso)
        folder, opened = "", handle.open(handle.find(source.path))
    prefix = folder.lower()
    try:
        with zipfile.ZipFile(opened) as archive:
            names = [n.replace("\\", "/").lower() for n in archive.namelist()]
    finally:
        handle.close()
    found = {n[len(prefix) :] for n in names if n.startswith(prefix) and not n.endswith("/")}
    source._file_names = frozenset(found)
    return found


def choose_source(
    sources: list[Source], wanted: list[str], order: tuple[str, ...], files=source_files
) -> tuple[Source, list[str]]:
    """The version of a car to build when it is in several sources, and why. First a
    player-selectable source over a non-selectable AI-traffic stub (`Source.playable`,
    Data_Car IsDrivable/IsSelectable); then the source missing the fewest of `wanted`
    (the files the conversion reads, lower case: port_car.WANTED for the car); on a tie,
    `order`'s game first (port_car.GAME_PREFERENCE), a disc before a DLC pack. On the 28
    cars in both FH1 and the FM4 DLC, both versions are playable and hold every wanted
    file, so they tie and keep FH1's (research/forza-sources.md, "Cars in several
    sources")."""
    listings = {id(s): files(s) for s in sources}  # each source's zip directory, read once
    missing = {id(s): [w for w in wanted if w not in listings[id(s)]] for s in sources}
    notes = [
        f"{s.where}: "
        + (f"no {', '.join(missing[id(s)])}" if missing[id(s)] else f"all {len(wanted)} inputs")
        + ("" if s.playable else ", not player-selectable")
        for s in sources
    ]
    rank = {g: i for i, g in enumerate(order)}
    best = min(sources, key=lambda s: (not s.playable, len(missing[id(s)]), rank.get(s.game, len(rank)), s.dlc))
    return best, notes


def scan_dlc(package: Package) -> list[Source]:
    """The cars of one DLC package file (none for a pack without cars, e.g. the track pack)."""
    with package.path.open("rb") as stream:
        return package_sources(Stfs(stream), package.game, package.where, str(package.path))


def _has_table(db: sqlite3.Connection, name: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


PACK_STRINGS = ("Data_Car.str", "List_CarMake.str", "List_FamilyModel.str")


UI_TEXTURES = "media/ui/textures/"  # a pack's UI textures (maker logos), as the disc's Media/UI/Textures.zip


def pack_contents(package: Package) -> tuple[list, list, dict[str, tuple[str, str]]]:
    """(the pack's media/db/patch/*_merge.slt databases (sqlite3, in memory; the caller closes
    them), its EN/ string tables (forza_strings.Strings), {UI texture name under
    media/UI/Textures/, lower case: (inner zip, member)}) from its Media/DLCZips/*.zip."""
    dbs, strings, ui = [], [], {}
    try:
        with package.path.open("rb") as stream:
            pkg = Stfs(stream)
            for inner in pkg.files():
                low = inner.path.lower()
                if inner.is_dir or not fnmatch.fnmatch(low, "media/dlczips/*.zip"):
                    continue
                archive = ForzaZip(pkg.open(inner))
                entries = {i.filename.replace("\\", "/").lower(): i for i in archive.entries()}
                if fnmatch.fnmatch(low, "media/dlczips/stringtables_*.zip"):
                    tables = {
                        n: archive.read(entries[f"en/{n.lower()}"])
                        for n in PACK_STRINGS
                        if f"en/{n.lower()}" in entries
                    }
                    if tables:
                        strings.append(forza_strings.Strings.of(tables))
                    continue
                for name, entry in sorted(entries.items()):
                    if fnmatch.fnmatch(name, "media/db/patch/*_merge.slt"):
                        db = sqlite3.connect(":memory:")
                        db.deserialize(archive.read(entry))
                        dbs.append(db)
                    elif name.startswith(UI_TEXTURES) and not name.endswith("/"):
                        ui[name[len(UI_TEXTURES) :]] = (inner.path, entry.filename)
    except BaseException:
        for db in dbs:
            db.close()
        raise
    return dbs, strings, ui


def pack_info(package: Package, disc_db: Path | None = None, disc_strings=None) -> dict[str, dict]:
    """{media lower: {display, model_short, year, make, family}} of a pack's cars, from the pack
    itself: Data_Car of its media/db/patch/*_merge.slt (SQLite, the rows the pack adds to
    gamedb.slt, in a Media/DLCZips/*.zip) and the EN/ tables of its StringTables_pri_*.zip.
    A maker or family whose row the pack doesn't carry (Porsche's is in the Porsche pack,
    Alfa Romeo's only on the disc) comes from `disc_db` (FM4's gamedb.slt) and its text from
    `disc_strings` (forza_strings.Strings of FM4's disc), when given."""
    dbs, strings, _ = pack_contents(package)
    try:
        media = [
            m for db in dbs if _has_table(db, "Data_Car") for (m,) in db.execute("SELECT MediaName FROM Data_Car") if m
        ]
        if disc_db is not None and Path(disc_db).is_file():
            dbs.append(sqlite3.connect(f"file:{Path(disc_db).as_posix()}?mode=ro", uri=True))
        if disc_strings is not None:
            strings.append(disc_strings)
        names = forza_strings.names_from(dbs, strings, media)
    finally:
        for db in dbs:
            db.close()
    return {m.lower(): v for m, v in names.items()}


ROSTER_CACHE_VERSION = 2


def _roster_cache_key(isos: list[Path], packages: list[Package] | None) -> str | None:
    if not isos and not packages:
        return None
    parts: list = [("v", ROSTER_CACHE_VERSION)]
    for p in isos:
        try:
            st = Path(p).stat()
        except OSError:
            return None
        parts.append(("iso", str(p), os.path.normcase(str(Path(p).resolve())), st.st_size, st.st_mtime_ns))
    for pkg in packages or ():
        try:
            st = pkg.path.stat()
        except OSError:
            return None
        parts.append(
            (
                "pkg",
                pkg.game,
                pkg.where,
                str(pkg.path),
                os.path.normcase(str(pkg.path.resolve())),
                st.st_size,
                st.st_mtime_ns,
            )
        )
    return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()[:24]


def _source_from_cache(raw: dict) -> Source:
    data = dict(raw)
    file_names = data.pop("file_names", None)
    src = Source(**data)
    if isinstance(file_names, list):
        src._file_names = frozenset(str(n) for n in file_names)
    return src


def _source_to_cache(src: Source, *, keep_files: bool) -> dict:
    out = dataclasses.asdict(src)
    if keep_files:
        file_names = getattr(src, "_file_names", None)
        if file_names is not None:
            out["file_names"] = sorted(file_names)
    return out


def _load_roster_cache(key: str) -> tuple[dict[str, Car], list[str]] | None:
    path = REPO / "out" / "cache" / "forza-roster.json"
    try:
        blob = json.loads(path.read_text(encoding="utf-8"))
        entry = blob.get(key)
        if not isinstance(entry, dict):
            return None
        cars = {
            k: Car(v["name"], [_source_from_cache(s) for s in v["sources"]], v.get("year"))
            for k, v in entry["cars"].items()
        }
        return cars, list(entry["notes"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _save_roster_cache(key: str, cars: dict[str, Car], notes: list[str]) -> None:
    from dsfforza.build import _fs

    path = REPO / "out" / "cache" / "forza-roster.json"
    if not path.parent.exists():
        return
    try:
        blob = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if not isinstance(blob, dict):
            blob = {}
    except (OSError, ValueError):
        blob = {}
    blob[key] = {
        "cars": {
            k: {
                "name": c.name,
                "year": c.year,
                "sources": [_source_to_cache(s, keep_files=len(c.sources) > 1) for s in c.sources],
            }
            for k, c in cars.items()
        },
        "notes": notes,
    }
    while len(blob) > 8:
        blob.pop(next(iter(blob)))
    with contextlib.suppress(OSError):
        _fs.write_atomic(path, json.dumps(blob, indent=1).encode("utf-8"), keep_if_locked=True)


def _pack_db_info(package: Package) -> tuple[dict[str, int], dict[str, bool]]:
    """(model years, player-selectable flags) from a DLC pack's Data_Car patch tables."""
    dbs, _, _ = pack_contents(package)
    years: dict[str, int] = {}
    playable: dict[str, bool] = {}
    try:
        for db in dbs:
            y, p = _read_gamedb_cars(db)
            years.update(y)
            playable.update(p)
    finally:
        for db in dbs:
            db.close()
    return years, playable


def _scan_roster_dlc(
    packages: list[Package] | None, cars: dict[str, Car], notes: list[str], dlc_years: dict[str, int]
) -> bool:
    """Scan DLC packages into cars/notes/dlc_years; returns True if an OSError left the scan incomplete."""
    incomplete = False
    for package in unique_packages(packages or []):
        try:  # a damaged package is skipped, as scan_packages skips one on a disc
            found = scan_dlc(package)
            pack_years, pack_playable = _pack_db_info(package)
        except (OSError, LookupError, ValueError, sqlite3.Error, struct.error, zipfile.BadZipFile) as error:
            if isinstance(error, OSError):
                incomplete = True
            notes.append(f"{package.path.name}: {package.where}; skipped ({type(error).__name__}: {error})")
            continue
        dlc_years.update(pack_years)
        notes.append(
            f"{package.path.name}: {package.where}, {sum(s.kind == 'car' for s in found)} cars, "
            f"{sum(s.kind == 'autovista' for s in found)} Autovista models"
        )
        for source in found:
            name = source.path.rstrip("/").rsplit("/", 1)[-1]
            key = name.lower()
            if key in pack_playable:
                source.playable = pack_playable[key]
            cars.setdefault(key, Car(name)).sources.append(source)
    return incomplete


def _apply_car_metadata(
    cars: dict[str, Car],
    years: dict[str, dict[str, int]],
    playable: dict[str, dict[str, bool]],
    dlc_years: dict[str, int],
) -> None:
    """Attach Data_Car model years and per-source player-selectable flags after scanning discs."""
    for key, car in cars.items():
        base = key[:-5] if key.endswith("_slod") else key
        for game in ("FM4", "FH1"):
            if car.year is None and base in years.get(game, {}):
                car.year = years[game][base]
        if car.year is None:  # a DLC car: its pack's own Data_Car row
            car.year = dlc_years.get(base)
        for source in car.sources:
            if not source.dlc and key in playable.get(source.game, {}):
                source.playable = playable[source.game][key]


def cached_gamedb(game: str, cache: Path, *, db_dir: Path | None = None, dlc: bool = False) -> Path | None:
    """Find an already-extracted gamedb.slt for `game` in `cache` or `db_dir` without touching ISOs.

    Checks `<cache>/<game>/gamedb.slt`, `<db_dir>/<game>_gamedb.slt`, and
    `<db_dir>/<game>/gamedb.slt` (default `db_dir`: `REPO / "out" / "db"`).
    When `dlc=True` and `game` is FM4, prefers a pre-merged `<cache>/fm4/dlc-*/gamedb.slt`
    (largest/newest first) before falling back to the disc gamedb.
    """
    g = game.lower()
    cache_root = Path(cache)
    if dlc and g == "fm4":
        fm4_dir = cache_root / "fm4"
        if fm4_dir.is_dir():
            dlc_dbs = [p for p in fm4_dir.glob("dlc-*/gamedb.slt") if p.is_file()]
            if dlc_dbs:
                return max(dlc_dbs, key=lambda p: (p.stat().st_size, p.stat().st_mtime_ns, p.parent.name))
    db_root = Path(db_dir) if db_dir is not None else REPO / "out" / "db"
    for candidate in (
        cache_root / g / "gamedb.slt",
        db_root / f"{g}_gamedb.slt",
        db_root / g / "gamedb.slt",
    ):
        if candidate.is_file():
            return candidate
    return None


def _read_gamedb_file(path: Path) -> tuple[dict[str, int], dict[str, bool]]:
    """(model years, player-selectable flags) from an extracted gamedb.slt on disk."""
    try:
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except (sqlite3.DatabaseError, OSError):
        return {}, {}
    try:
        return _read_gamedb_cars(db)
    except sqlite3.DatabaseError:
        return {}, {}
    finally:
        db.close()


def _cache_folder_files(folder: Path) -> tuple[list[str], int]:
    """(relative file paths in `folder` + its Physics/ subdir, total size in bytes)."""
    rel_files: list[str] = []
    total_size = 0
    try:
        entries = list(folder.iterdir())
    except OSError:
        return [], 0
    for item in entries:
        if item.is_file():
            rel_files.append(item.name)
            with contextlib.suppress(OSError):
                total_size += item.stat().st_size
        elif item.is_dir() and item.name.lower() == "physics":
            with contextlib.suppress(OSError):
                for sub in item.iterdir():
                    if sub.is_file():
                        rel_files.append(f"{item.name}/{sub.name}")
                        with contextlib.suppress(OSError):
                            total_size += sub.stat().st_size
    return rel_files, total_size


def _scan_cache_folder(folder: Path, game: str) -> Source | None:
    """Build a `Source` for an extracted car folder `<cache>/<game>/<media>/`, or None."""
    rel_files, total_size = _cache_folder_files(folder)
    if not any(f.lower().endswith(".carbin") for f in rel_files):
        return None
    media = folder.name
    if classify(media, rel_files) != "car":
        return None
    stamp_path = folder / "source.json"
    stamp: dict = {}
    if stamp_path.is_file():
        with contextlib.suppress(OSError, ValueError):
            parsed = json.loads(stamp_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                stamp = parsed
    src_game = str(stamp.get("game") or game).upper()
    where = str(stamp.get("where") or f"{src_game} (cache)")
    path = str(stamp.get("path") or f"media/cars/{media}.zip")
    iso = str(stamp.get("iso") or "")
    package = str(stamp.get("package") or "")
    stamp_files = [str(f).replace("\\", "/") for f in stamp.get("files", ()) if isinstance(f, str)]
    file_names = frozenset(n.lower() for n in (stamp_files or rel_files))
    src = Source(src_game, where, path, total_size, len(file_names), "car", iso=iso, package=package)
    src._file_names = file_names
    return src


def scan_cache(cache: Path, *, db_dir: Path | None = None) -> dict[str, Car]:
    """{media lower: Car} built from already-extracted `<cache>/{fh1,fm4}/<media>/` folders
    and extracted gamedbs (`<cache>/<game>/gamedb.slt`, `<cache>/fm4/dlc-*/gamedb.slt`,
    `<db_dir>/{fh1,fm4}_gamedb.slt`, or `<db_dir>/{fh1,fm4}/gamedb.slt`), with zero ISO reads."""
    cache_root = Path(cache)
    cars: dict[str, Car] = {}
    years: dict[str, dict[str, int]] = {}
    playable: dict[str, dict[str, bool]] = {}
    dlc_years: dict[str, int] = {}
    dlc_playable: dict[str, bool] = {}

    for game in ("FH1", "FM4"):
        game_dir = cache_root / game.lower()
        if not game_dir.is_dir():
            continue
        for folder in sorted(game_dir.iterdir(), key=lambda p: p.name.lower()):
            if not folder.is_dir():
                continue
            src = _scan_cache_folder(folder, game)
            if src is None:
                continue
            cars.setdefault(folder.name.lower(), Car(folder.name)).sources.append(src)
        disc_db = cached_gamedb(game, cache_root, db_dir=db_dir, dlc=False)
        if disc_db is not None:
            disc_y, disc_p = _read_gamedb_file(disc_db)
            years[game] = disc_y
            playable[game] = disc_p
        if game == "FM4":
            dlc_db = cached_gamedb("FM4", cache_root, db_dir=db_dir, dlc=True)
            if dlc_db is not None and dlc_db != disc_db:
                dlc_years, dlc_playable = _read_gamedb_file(dlc_db)
            else:
                dlc_years = years.get("FM4", {})
                dlc_playable = playable.get("FM4", {})

    _apply_car_metadata(cars, years, playable, dlc_years)
    for key, car in cars.items():
        for source in car.sources:
            if source.dlc and key in dlc_playable:
                source.playable = dlc_playable[key]
    return cars


def roster(isos: list[Path], packages: list[Package] | None = None) -> tuple[dict[str, Car], list[str]]:
    """{media lower: Car} of the disc images, plus the cars of the DLC `packages` when given
    (dlc_packages(); the build's: fm4_dlc.packages())."""
    cache_key = _roster_cache_key(isos, packages)
    if cache_key is not None:
        cached = _load_roster_cache(cache_key)
        if cached is not None:
            return cached
    cars: dict[str, Car] = {}
    notes = []
    years: dict[str, dict[str, int]] = {}
    playable: dict[str, dict[str, bool]] = {}
    dlc_years: dict[str, int] = {}
    incomplete = False
    for disc in identify_all(isos):
        iso = disc.path
        if disc.game is None:
            if disc.error.startswith("can't read it:"):
                incomplete = True
            notes.append(f"{iso.name}: {disc.where}; skipped")
            continue
        image = XIso(iso)
        try:
            game, where = disc.game, disc.where
            found = scan_disc_zips(image, game, where) + scan_packages(image, game, where)
            for source in found:
                source.iso = str(iso)
            disc_years, disc_playable = car_db_info(image)
            years.setdefault(game, {}).update(disc_years)
            playable.setdefault(game, {}).update(disc_playable)
            notes.append(
                f"{iso.name}: {where}, {sum(s.kind == 'car' for s in found)} cars, "
                f"{sum(s.kind == 'autovista' for s in found)} Autovista models, "
                f"{sum(s.kind not in ('car', 'autovista') for s in found)} other"
            )
        finally:
            image.close()
        for source in found:
            name = source.path.rstrip("/").rsplit("/", 1)[-1]
            name = name[:-4] if name.lower().endswith(".zip") else name
            car = cars.setdefault(name.lower(), Car(name))
            car.sources.append(source)
    if _scan_roster_dlc(packages, cars, notes, dlc_years):
        incomplete = True
    _apply_car_metadata(cars, years, playable, dlc_years)
    if cache_key is not None and not incomplete:
        _save_roster_cache(cache_key, cars, notes)
    return cars, notes


@dataclass(frozen=True)
class Disc:
    """What a disc image is, from its content."""

    path: Path
    game: str | None = None  # "FH1" / "FM4"; None: not a Forza disc (error says why)
    disc: int = 0  # 1-based
    discs: int = 0  # discs in the set
    error: str = ""

    @property
    def where(self) -> str:
        """ "FH1", "FM4 disc 1", or why the image isn't a Forza disc."""
        if self.game is None:
            return f"not a Forza disc ({self.error})"
        return f"{self.game} disc {self.disc}" if self.discs > 1 else self.game


_IDENTIFIED: dict[str, tuple[int, int, Disc]] = {}


def default_images() -> list[Path]:
    """The disc images when none are given: every *.iso in assets/, any names."""
    return sorted((REPO / "assets").glob("*.iso"))


def identify(iso: str | Path) -> Disc:
    """The game and disc of an image, read from its default.xex (a few sectors), whatever
    the file is called; cached by path, size and modification time."""
    path = Path(iso)
    try:
        st = path.stat()
    except OSError as error:
        return Disc(path, error=f"can't read it: {error.strerror or error}")
    key = os.path.normcase(path.resolve())
    hit = _IDENTIFIED.get(key)
    if hit and hit[:2] == (st.st_size, st.st_mtime_ns):
        return dataclasses.replace(hit[2], path=path)
    try:
        image = XIso(path)
    except ValueError:
        found = Disc(path, error="not an Xbox 360 disc image")
    except OSError as error:
        return Disc(path, error=f"can't read it: {error.strerror or error}")
    else:
        try:
            title, disc, discs = xex_title(image)
        except KeyError:
            found = Disc(path, error="no default.xex")
        except (ValueError, struct.error) as error:
            found = Disc(path, error=f"default.xex: {error}")
        else:
            game = TITLES.get(title)
            found = Disc(path, game, disc, discs, "" if game else f"title ID {title:08X}, another game")
        finally:
            image.close()
    _IDENTIFIED[key] = (st.st_size, st.st_mtime_ns, found)
    return found


def identify_all(isos: list[Path] | None = None) -> list[Disc]:
    """`identify` for each image (default: assets/*.iso), each file once, in order."""
    out, seen = [], set()
    for iso in default_images() if isos is None else isos:
        key = os.path.normcase(Path(iso).resolve())
        if key not in seen:
            seen.add(key)
            out.append(identify(iso))
    return out


def game_discs(isos: list[Path] | None = None) -> dict[str, Path]:
    """{"FH1": image, "FM4": disc 1, "FM4 disc 2": ...} of the given disc images (default:
    assets/*.iso), by default.xex's title and disc number, whatever the files are called.
    Of two images of one disc, the first; images that aren't Forza discs are left out."""
    out: dict[str, Path] = {}
    for d in identify_all(isos):
        if d.game:
            out.setdefault(d.game if d.disc <= 1 else f"{d.game} disc {d.disc}", d.path)
    return out


def first_disc(isos: list[Path] | None, game: str) -> Path | None:
    """game_discs(isos).get(game): `game`'s disc 1 (or its only disc)."""
    game = game.upper()
    return next((d.path for d in identify_all(isos) if d.game == game and d.disc <= 1), None)


def discs_of(isos: list[Path] | None, game: str) -> list[Path]:
    """Every disc image of `game` ("FH1"/"fm4"), disc 1 first."""
    game = game.upper()
    found = [(d.disc, d.path) for d in identify_all(isos) if d.game == game]
    by_disc: dict[int, Path] = {}
    for n, path in found:
        by_disc.setdefault(n, path)
    return [by_disc[n] for n in sorted(by_disc)]


def disc_summary(discs: list[Disc]) -> tuple[list[str], list[str]]:
    """(what the images are, e.g. ["FH1", "FM4 disc 1", "FM4 disc 2"]; notes: images that
    aren't Forza discs, a second image of one disc, a game or a disc of a set that isn't
    there)."""
    found, notes, seen = [], [], {}
    for d in discs:
        if d.game is None:
            notes.append(f"{d.path.name} is {d.where}; skipped")
        elif (d.game, d.disc) in seen:
            notes.append(f"{d.path.name} is {d.where} again (also {seen[d.game, d.disc].name}); skipped")
        else:
            seen[d.game, d.disc] = d.path
            found.append(d.where)
    for game in sorted(set(TITLES.values()) - {d.game for d in discs}):
        notes.append(f"no {game} disc: its cars are skipped")
    for game in sorted({d.game for d in discs if d.game}):
        count = max(d.discs for d in discs if d.game == game)
        for n in range(1, count + 1):
            if (game, n) not in seen:
                notes.append(f"no {game} disc {n}: its cars are skipped")
    return found, notes


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("isos", nargs="*", type=Path)
    parser.add_argument("--tsv", type=Path, help="write the roster as TSV")
    parser.add_argument("--all", action="store_true", help="include non-car archives (Shared, Driver, ...)")
    parser.add_argument(
        "--dlc",
        type=Path,
        nargs="?",
        const=default_dlc_root(),
        help="also the FM4 DLC packages under DIR (default assets/), found by their STFS headers",
    )
    args = parser.parse_args(argv)
    isos = args.isos or default_images()
    packages = dlc_packages(args.dlc) if args.dlc else None
    cars, notes = roster(isos, packages)
    if packages is not None:
        found, package_notes = package_summary(packages)
        notes += [f"FM4 DLC packs: {len(found)}", *package_notes]
    shown = sorted(
        (c for c in cars.values() if args.all or c.kind in ("car", "autovista")), key=lambda c: c.name.lower()
    )

    rows = []
    for car in shown:
        where = "; ".join(f"{s.where} ({s.size / 1e6:.1f} MB)" for s in car.sources)
        rows.append((car.name, car.kind, car.games, str(car.year or ""), where))
    if args.tsv:
        with args.tsv.open("w", encoding="utf-8", newline="\n") as out:
            out.write("media_name\tkind\tgames\tyear\tsources\n")
            for row in rows:
                out.write("\t".join(row) + "\n")
    else:
        for name, kind, games, year, where in rows:
            print(f"{name:34} {kind:9} {games:8} {year:4}  {where}")

    print("", file=sys.stderr)
    for note in notes:
        print(note, file=sys.stderr)
    real = [c for c in cars.values() if c.kind == "car"]
    auto = [c for c in cars.values() if c.kind == "autovista"]
    by_games = defaultdict(int)
    for c in real:
        by_games[c.games] += 1
    print(
        f"unique cars: {len(real)} ({', '.join(f'{g}: {n}' for g, n in sorted(by_games.items()))}); "
        f"Autovista models: {len(auto)}",
        file=sys.stderr,
    )
    per_source = defaultdict(int)
    for c in real:
        for s in c.sources:
            per_source[s.where] += 1
    for where, n in sorted(per_source.items()):
        print(f"  {where}: {n}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
