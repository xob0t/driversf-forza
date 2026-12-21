"""FM4 DLC packs in the build: which packs are used, and the FM4 gamedb with their rows.

The packs are the FM4 DLC packages under assets/ (forza_roster.dlc_packages, found by their
STFS header, any folder and file name). They are used by default; DSFF_FM4_DLC=0 in the
environment (or `--no-fm4-dlc` on port_batch and install, which set it) leaves them out, so
the roster, the car lists and the gamedb are the discs' again.

The merged gamedb is FM4's disc gamedb.slt plus every pack's media/db/patch/<N>_merge.slt
(SQLite, in the pack's Media/DLCZips/<N>_pri_65.zip), merged as FM4 merges them: it ATTACHes
the patch file and appends each of its tables to the database's, `ATTACH '%s' AS filedb`,
`INSERT INTO [%s%s] SELECT * FROM filedb.[%s]` (strings at 0x820D2170 and 0x820D281C of
FM4's default.xex, research/forza-sources.md "The DLC gamedb"). Where the disc's table has
a primary key a row already holds, the first row stays (what FM4 does on that constraint
error isn't decoded; on the user's 16 packs it changes no value the converter reads: every
such row of the tables it reads is the same as the disc's or the earlier pack's, and the one
table where a key meets other values, List_UpgradeCarBodyTireWidthRear, holds the DLC
SHE_GT500428CJ_69's upgrade rows, which the converter doesn't read). No pack row shares its
key with a row of a disc car's in Data_Car, Data_CarBody, Combo_Colors or Data_Engine.

It is written once per set of packs, to out/cache/fm4/dlc-<key>/gamedb.slt (the key: a hash
of the disc gamedb's size and each pack's display name and size). The disc's own copies
(out/cache/fm4/gamedb.slt, out/db/fm4_gamedb.slt) stay as they are. A disc car is built from
the disc gamedb (`for_source`); a DLC car from the merged one. Readers that look a car up by
its media name in "FM4's gamedb" (host selection, handling, wheel clearance, render_compare)
get the merged one (`gamedb_path`): it holds every disc row unchanged.

    uv run dsff fm4_dlc [--cache out/cache]       the packs found and the merged gamedb
"""

from __future__ import annotations

import argparse
import contextlib
import fnmatch
import hashlib
import json
import os
import sqlite3
import struct
import zipfile
from pathlib import Path

from dsfforza import REPO
from dsfforza.build import _fs

ENV = "DSFF_FM4_DLC"  # "0": leave the packs out (port_batch/install --no-fm4-dlc)
FORMAT = 1  # of the merged database (bump when the merge changes)
FOLDER = "dlc-{key}"  # under <cache>/fm4/
PATCH = "media/db/patch/*_merge.slt"  # a pack's gamedb rows (research/forza-sources.md, "FM4 DLC packs")


def enabled() -> bool:
    """Whether the build uses the FM4 DLC packs found (on unless DSFF_FM4_DLC is 0/no/off)."""
    return os.environ.get(ENV, "").strip().lower() not in ("0", "no", "off", "false")


def disable() -> None:
    """--no-fm4-dlc: this process and the workers it starts leave the packs out."""
    os.environ[ENV] = "0"


def packages(root: Path | None = None) -> list:
    """The FM4 DLC packs the build uses: one package per pack, from assets/ (or `root`), in
    path order; none when turned off (DSFF_FM4_DLC=0)."""
    from dsfforza.build import forza_roster

    return forza_roster.unique_packages(forza_roster.dlc_packages(root)) if enabled() else []


def key(disc: Path, packs: list) -> str:
    """The merged gamedb's key: the disc gamedb's size, each pack's display name and size."""
    parts = [f"format {FORMAT}", f"disc {Path(disc).stat().st_size}"]
    parts += sorted(f"{p.name}|{p.path.stat().st_size}" for p in packs)
    return hashlib.sha1("\n".join(parts).encode()).hexdigest()[:12]


def patch_files(package) -> list[tuple[int, str, bytes]]:
    """(N, name, bytes) of a pack's media/db/patch/<N>_merge.slt files."""
    from dsfforza.formats.forzazip import ForzaZip
    from dsfforza.formats.stfs import Stfs

    out = []
    with package.path.open("rb") as stream:
        pkg = Stfs(stream)
        for inner in pkg.files():
            low = inner.path.lower()
            if inner.is_dir or not fnmatch.fnmatch(low, "media/dlczips/*.zip") or "stringtables" in low:
                continue
            archive = ForzaZip(pkg.open(inner))
            for info in archive.entries():
                name = info.filename.replace("\\", "/").lower()
                if fnmatch.fnmatch(name, PATCH):
                    stem = name.rsplit("/", 1)[-1].split("_", 1)[0]
                    out.append((int(stem) if stem.isdigit() else 0, name, archive.read(info)))
    return out


def _tables(db: sqlite3.Connection, schema: str = "main") -> dict[str, str]:
    rows = db.execute(f"SELECT name, sql FROM {schema}.sqlite_master WHERE type = 'table'")
    return {name: sql for name, sql in rows if not name.startswith("sqlite_")}


def _columns(db: sqlite3.Connection, table: str, schema: str = "main") -> list[str]:
    return [row[1] for row in db.execute(f'PRAGMA {schema}.table_info("{table}")')]


def merge(disc: Path, patches: list[tuple[int, str, bytes]], target: Path) -> dict:
    """Write `target`: the disc gamedb with every patch's rows appended, table by table, as
    FM4's INSERT INTO [t] SELECT * FROM filedb.[t] does (by column name, so a patch with the
    columns in another order still lands right; a table the disc lacks is created from the
    patch's own CREATE). Where the disc's table has a primary key that a row already holds,
    the first row stays (OR IGNORE): the disc's, then the patches' in N order (the patch
    name's number). On the user's 16 packs every such row of a table the converter reads is
    the same as the one kept (List_FamilyModel, List_CarMake), so keeping or replacing gives
    the same values. Returns {patch name: rows added}."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    temp.write_bytes(Path(disc).read_bytes())
    counts = {}
    scratch = target.parent / f"patch.{os.getpid()}.slt"
    try:
        db = sqlite3.connect(temp)
        try:
            for _n, name, data in sorted(patches):
                scratch.write_bytes(data)
                db.execute("ATTACH DATABASE ? AS filedb", (str(scratch),))
                try:
                    have = _tables(db)
                    added = 0
                    for table, sql in sorted(_tables(db, "filedb").items()):
                        if table not in have:
                            db.execute(sql)
                        mine = set(_columns(db, table))
                        cols = [c for c in _columns(db, table, "filedb") if c in mine]
                        names = ", ".join(f'"{c}"' for c in cols)
                        added += db.execute(
                            f'INSERT OR IGNORE INTO main."{table}" ({names}) SELECT {names} FROM filedb."{table}"'
                        ).rowcount
                    db.commit()
                    counts[name] = added
                finally:
                    db.execute("DETACH DATABASE filedb")
        finally:
            db.close()
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
        scratch.unlink(missing_ok=True)
    return counts


def merged_gamedb(isos: list[Path], cache: Path, packs: list | None = None, log=print) -> Path | None:
    """The merged FM4 gamedb for `packs` (default: packages()), written when missing; None
    without packs or without FM4's disc gamedb."""
    from dsfforza.build import _fs, port_car

    packs = packages() if packs is None else packs
    if not packs:
        return None
    disc = port_car.extract_gamedb(isos, "FM4", cache)
    if disc is None:
        return None
    folder = Path(cache) / "fm4" / FOLDER.format(key=key(disc, packs))
    target = folder / "gamedb.slt"
    if target.exists():
        return target
    patches = [p for pack in packs for p in patch_files(pack)]
    counts = merge(disc, patches, target)
    stamp = {"disc": str(disc), "packs": [p.name for p in packs], "patches": counts}
    _fs.write_atomic(folder / "merge.json", json.dumps(stamp, indent=1).encode(), keep_if_locked=True)
    log(f"FM4 gamedb with {len(packs)} DLC packs: {sum(counts.values())} rows from {len(counts)} patches -> {target}")
    return target


def gamedb(isos: list[Path], game: str, cache: Path) -> Path | None:
    """A game's gamedb for lookups by media name: FM4's merged one when packs are used, else
    the disc's (port_car.extract_gamedb)."""
    from dsfforza.build import port_car

    if game.upper() == "FM4":
        merged = merged_gamedb(isos, cache)
        if merged is not None:
            return merged
    return port_car.extract_gamedb(isos, game, cache)


def for_source(source, isos: list[Path], cache: Path) -> Path | None:
    """The gamedb a car is built from: the merged one for a DLC car, the disc's otherwise (so
    a disc car's inputs are the same file as without the packs)."""
    from dsfforza.build import port_car

    if source.dlc:
        return merged_gamedb(isos, cache) or port_car.extract_gamedb(isos, source.game, cache)
    return port_car.extract_gamedb(isos, source.game, cache)


def existing(cache: Path | None = None) -> Path | None:
    """The merged FM4 gamedb already written for the packs found now, or None (nothing is
    extracted or written: for readers outside the build)."""
    cache = Path(cache) if cache else REPO / "out" / "cache"
    disc = cache / "fm4" / "gamedb.slt"
    packs = packages()
    if not packs or not disc.is_file():
        return None
    target = cache / "fm4" / FOLDER.format(key=key(disc, packs)) / "gamedb.slt"
    return target if target.is_file() else None


def gamedb_path(game: str, folder: Path | None = None) -> Path:
    """`game`'s gamedb for the readers of out/db/<game>_gamedb.slt (dsff game_data prepare):
    FM4's merged one when it has been written for the packs found, else that file."""
    if game.upper() == "FM4" and (merged := existing()) is not None:
        return merged
    return (Path(folder) if folder else REPO / "out" / "db") / f"{game.lower()}_gamedb.slt"


def beside(car_folder: Path) -> Path:
    """The gamedb next to an extracted car folder (<cache>/<game>/<car>/..): FM4's merged one
    when written for the packs found, else <cache>/<game>/gamedb.slt."""
    parent = Path(car_folder).parent
    if parent.name.lower() == "fm4" and (merged := existing(parent.parent)) is not None:
        return merged
    return parent / "gamedb.slt"


def car_names(media: list[str], isos: list[Path] | None = None, cache: Path | None = None) -> dict[str, dict]:
    """{media: {make, display, model_short, family, year}} of the DLC cars among `media`, from
    their own packs (forza_roster.pack_info: the pack's Data_Car rows and EN string tables, a
    maker or family the pack lacks from FM4's disc gamedb and string tables)."""
    from dsfforza.build import forza_roster
    from dsfforza.formats import forza_strings

    packs = packages()
    if not packs or not media:
        return {}
    cache_root = Path(cache) if cache else REPO / "out" / "cache"
    disc_db = cache_root / "fm4" / "gamedb.slt"
    has_db = disc_db.is_file()
    strings_dir = cache_root / "fm4" / "strings"
    try:
        disc_strings = forza_strings.Strings("fm4", cache=strings_dir, isos=isos)
    except LookupError:  # no FM4 disc: the packs' own tables only
        disc_strings = None
    db_arg = disc_db if has_db else None
    if has_db:
        st_db = disc_db.stat()
        db_key = (os.path.normcase(str(disc_db.resolve())), st_db.st_size, st_db.st_mtime_ns)
    else:
        db_key = None
    disc_key = (db_key, os.path.normcase(str(strings_dir.resolve())), disc_strings is not None)
    wanted = {m.lower(): m for m in media}
    out = {}
    for pack in packs:
        try:
            st = pack.path.stat()
            pack_key = (os.path.normcase(str(pack.path.resolve())), st.st_size, st.st_mtime_ns)
        except OSError:
            info = forza_roster.pack_info(pack, db_arg, disc_strings)
        else:
            info = _pack_info_cached(pack, pack_key, db_arg, disc_strings, disc_key)
        out.update({wanted[k]: v for k, v in info.items() if k in wanted and wanted[k] not in out})
    return out


_SOURCE_INFO: dict[tuple, dict[str, dict]] = {}
_PACK_INFO_CACHE_FORMAT = 1
_PACK_INFO_DISK_LOADED: dict[str, dict[str, dict[str, dict]]] = {}


def _pack_info_disk_path(disc_db: Path | None) -> Path:
    if disc_db is not None:
        return Path(disc_db).parent / "pack-info.json"
    env_cache = os.environ.get("DSFFORZA_CACHE_DIR")
    base = Path(env_cache) if env_cache and env_cache.strip() else (REPO / "out" / "cache")
    return base / "fm4" / "pack-info.json"


def _pack_info_disk_key(pack_key: tuple, disc_key) -> str:
    return json.dumps([list(pack_key), disc_key], separators=(",", ":"))


def _load_pack_info_disk(disk_path: Path) -> dict[str, dict[str, dict]]:
    ns = os.path.normcase(str(disk_path.resolve()))
    cached = _PACK_INFO_DISK_LOADED.get(ns)
    if cached is not None:
        return cached
    entries: dict[str, dict[str, dict]] = {}
    if disk_path.is_file():
        raw = _fs.read_json(disk_path)
        if isinstance(raw, dict) and raw.get("format") == _PACK_INFO_CACHE_FORMAT:
            raw_entries = raw.get("entries")
            if isinstance(raw_entries, dict):
                entries = {k: v for k, v in raw_entries.items() if isinstance(k, str) and isinstance(v, dict)}
    _PACK_INFO_DISK_LOADED[ns] = entries
    return entries


def _pack_info_cached(pack, pack_key: tuple, disc_db: Path | None = None, disc_strings=None, disc_key=None) -> dict:
    """Cached forza_roster.pack_info keyed by the pack file and optional disc DB/strings."""
    from dsfforza.build import forza_roster

    key = (pack_key, disc_key)
    hit = _SOURCE_INFO.get(key)
    if hit is not None:
        return hit
    disk_path = _pack_info_disk_path(disc_db)
    disk_entries = _load_pack_info_disk(disk_path)
    dkey = _pack_info_disk_key(pack_key, disc_key)
    disk_hit = disk_entries.get(dkey)
    if disk_hit is not None:
        _SOURCE_INFO[key] = disk_hit
        return disk_hit
    info = forza_roster.pack_info(pack, disc_db, disc_strings)
    _SOURCE_INFO[key] = info
    disk_entries[dkey] = info
    payload = {"format": _PACK_INFO_CACHE_FORMAT, "entries": disk_entries}
    with contextlib.suppress(OSError):
        _fs.write_atomic(disk_path, json.dumps(payload, separators=(",", ":")).encode("utf-8"), keep_if_locked=True)
    return info


def _disc_lookup(cache: Path | None, isos: list[Path] | None) -> tuple[Path | None, object, tuple | None]:
    """FM4's disc gamedb and EN string tables for a pack car whose maker row lives on the disc
    (e.g. JEE_Wrangler_12 -> Jeep). Returns (None, None, None) when no disc gamedb is available."""
    from dsfforza.build import port_car
    from dsfforza.formats import forza_strings

    root = Path(cache) if cache else REPO / "out" / "cache"
    disc_db = root / "fm4" / "gamedb.slt"
    if not disc_db.is_file() and isos:
        extracted = port_car.extract_gamedb(isos, "FM4", root)
        if extracted is not None:
            disc_db = extracted
    if not disc_db.is_file():
        return None, None, None
    st = disc_db.stat()
    db_key = (os.path.normcase(str(disc_db.resolve())), st.st_size, st.st_mtime_ns)
    strings_dir = root / "fm4" / "strings"
    try:
        disc_strings = forza_strings.Strings("fm4", cache=strings_dir, isos=isos)
    except (LookupError, OSError, ValueError):
        disc_strings = None
    str_key = (os.path.normcase(str(strings_dir.resolve())), disc_strings is not None)
    return disc_db, disc_strings, (db_key, str_key)


def source_make(source, media: str, cache: Path | None = None, isos: list[Path] | None = None) -> str | None:
    """A DLC car's maker name (List_CarMake.DisplayName) from its own pack (forza_roster.pack_info),
    falling back to FM4's disc gamedb and EN string tables when the maker row lives on the disc
    (e.g. JEE_Wrangler_12 -> "Jeep"). None when `source` isn't a readable DLC package or lacks it."""
    from dsfforza.build import forza_roster

    if not getattr(source, "dlc", False) or not getattr(source, "package", ""):
        return None
    pack_path = Path(source.package)
    try:
        st = pack_path.stat()
    except OSError:
        return None
    pack = forza_roster.identify_package(pack_path)
    if pack is None or pack.game is None:
        return None
    pack_key = (os.path.normcase(str(pack_path.resolve())), st.st_size, st.st_mtime_ns)
    media_l = media.lower()
    try:
        info = _pack_info_cached(pack, pack_key)
    except (OSError, LookupError, ValueError, sqlite3.Error, struct.error, zipfile.BadZipFile):
        return None
    make = (info.get(media_l) or {}).get("make")
    if make:
        return make
    # Maker row lives on FM4's disc (e.g. Jeep for JEE_Wrangler_12): retry with the disc DB/strings.
    disc_db, disc_strings, disc_key = _disc_lookup(cache, isos)
    if disc_db is None:
        return None
    try:
        info = _pack_info_cached(pack, pack_key, disc_db, disc_strings, disc_key)
    except (OSError, LookupError, ValueError, sqlite3.Error, struct.error, zipfile.BadZipFile):
        return None
    return (info.get(media_l) or {}).get("make") or None


_PACK_UI_CACHE: dict[tuple[str, tuple[tuple[str, int, int, int, int], ...]], PackUI] = {}
_PACK_UI_CACHE_FORMAT = 2


def _pack_ui_key(packs: list) -> tuple[tuple[str, int, int, int, int], ...] | None:
    items: list[tuple[str, int, int, int, int]] = []
    for p in packs:
        try:
            path = Path(p.path).resolve()
            st = path.stat()
        except (AttributeError, OSError):
            return None
        items.append((os.path.normcase(str(path)), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns))
    return tuple(items)


def _pack_ui_disk_path() -> Path | None:
    env_cache = os.environ.get("DSFFORZA_CACHE_DIR")
    base = Path(env_cache) if env_cache and env_cache.strip() else (REPO / "out" / "cache")
    return base / "fm4" / "pack-ui.json"


def _load_pack_ui_disk(
    disk_path: Path, key: tuple[tuple[str, int, int, int, int], ...]
) -> tuple[dict[str, tuple[Path, str, str]], dict[str, str]] | None:
    """Validate and decode the persisted PackUI disk cache; returns None on any schema mismatch."""
    raw = _fs.read_json(disk_path)
    if not isinstance(raw, dict) or raw.get("format") != _PACK_UI_CACHE_FORMAT:
        return None
    raw_key = raw.get("key")
    if not isinstance(raw_key, list) or len(raw_key) != len(key):
        return None
    for got, exp in zip(raw_key, key, strict=True):
        if (
            not isinstance(got, list)
            or len(got) != 5
            or not isinstance(got[0], str)
            or any(type(got[i]) is not int for i in range(1, 5))
            or tuple(got) != exp
        ):
            return None
    files_raw = raw.get("files")
    keys_raw = raw.get("keys")
    if not isinstance(files_raw, dict) or not isinstance(keys_raw, dict):
        return None
    allowed_paths = {item[0] for item in key}
    files: dict[str, tuple[Path, str, str]] = {}
    for k, v in files_raw.items():
        if (
            not isinstance(k, str)
            or not isinstance(v, list)
            or len(v) != 3
            or not all(isinstance(part, str) and part for part in v)
        ):
            return None
        p = Path(v[0])
        if not p.is_absolute():
            return None
        try:
            norm = os.path.normcase(str(p.resolve()))
        except OSError:
            return None
        if norm not in allowed_paths:
            return None
        files[k] = (p, v[1], v[2])
    keys: dict[str, str] = {}
    for k, v in keys_raw.items():
        if not isinstance(k, str) or not isinstance(v, str):
            return None
        keys[k] = v
    return files, keys


class PackUI:
    """The packs' UI textures (media/UI/Textures/ in each pack's Media/DLCZips/*.zip, laid out
    as the disc's Media/UI/Textures.zip) and their makers' logo keys: List_CarMake.IconPathBase
    of each maker row in a pack's gamedb patch ("AUS" for Austin-Healey, whose logo is
    UI4/Logos/Manufacturer_Logos/L_MAN_AUS_Logo.xds), by the maker's name (the pack's EN
    List_CarMake text, lower case). For gui_assets.ForzaUI.logo: the makers only the packs have."""

    @classmethod
    def cached(cls, packs: list) -> PackUI:
        """Return a cached `PackUI` (memory + disk cache keyed by cache root and pack identity)."""
        key = _pack_ui_key(packs)
        if key is None:
            return cls(packs)
        disk_path = _pack_ui_disk_path()
        cache_ns = os.path.normcase(str(disk_path.resolve())) if disk_path is not None else ""
        mem_key = (cache_ns, key)
        hit = _PACK_UI_CACHE.get(mem_key)
        if hit is not None:
            return hit
        if disk_path is not None and disk_path.is_file():
            loaded = _load_pack_ui_disk(disk_path, key)
            if loaded is not None:
                inst = cls.__new__(cls)
                inst.files, inst.keys = loaded
                if len(_PACK_UI_CACHE) >= 4:
                    _PACK_UI_CACHE.clear()
                _PACK_UI_CACHE[mem_key] = inst
                return inst
        inst = cls(packs)
        if len(_PACK_UI_CACHE) >= 4:
            _PACK_UI_CACHE.clear()
        _PACK_UI_CACHE[mem_key] = inst
        if disk_path is not None:
            try:
                payload = {
                    "format": _PACK_UI_CACHE_FORMAT,
                    "key": [list(x) for x in key],
                    "files": {k: [str(v[0].resolve()), v[1], v[2]] for k, v in inst.files.items()},
                    "keys": inst.keys,
                }
                _fs.write_atomic(disk_path, json.dumps(payload, sort_keys=True), keep_if_locked=True)
            except OSError:
                pass
        return inst

    def __init__(self, packs: list):
        from dsfforza.build import forza_roster

        self.files: dict[str, tuple[Path, str, str]] = {}  # name lower -> (package, inner zip, member)
        self.keys: dict[str, str] = {}
        for pack in packs:
            dbs, strings, ui = forza_roster.pack_contents(pack)
            try:
                for name, (inner, member) in ui.items():
                    self.files.setdefault(name, (pack.path, inner, member))
                for db in dbs:
                    try:
                        rows = db.execute("SELECT DisplayName, IconPathBase FROM List_CarMake").fetchall()
                    except sqlite3.OperationalError:  # a patch without maker rows
                        continue
                    for ref, key in rows:
                        text = next((t for table in strings if (t := table.get(ref)) is not None), None)
                        if text and key:
                            self.keys.setdefault(text.lower(), key)
            finally:
                for db in dbs:
                    db.close()

    def read(self, name: str) -> bytes | None:
        """A texture's bytes by its name under Textures/ (any case), or None."""
        from dsfforza.formats.forzazip import ForzaZip
        from dsfforza.formats.stfs import Stfs

        hit = self.files.get(name.lower())
        if hit is None:
            return None
        path, inner, member = hit
        with Path(path).open("rb") as stream:
            pkg = Stfs(stream)
            entry = next(f for f in pkg.files() if f.path == inner)
            archive = ForzaZip(pkg.open(entry))
            return archive.read(next(i for i in archive.entries() if i.filename == member))


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cache", type=Path, default=REPO / "out" / "cache")
    parser.add_argument("--iso", type=Path, action="append", help="disc images (default assets/*.iso)")
    args = parser.parse_args(argv)
    from dsfforza.build import forza_roster

    packs = packages()
    print(f"FM4 DLC packs: {len(packs)}" + ("" if enabled() else f" (turned off: {ENV}=0)"))
    for p in packs:
        print(f"  {p.name}: {p.path}")
    isos = [p.resolve() for p in (args.iso or forza_roster.default_images())]
    print(f"merged gamedb: {merged_gamedb(isos, args.cache, packs)}")


if __name__ == "__main__":
    main()
