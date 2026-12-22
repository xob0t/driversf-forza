"""Forza localised string tables (.str, "LSB2") and the "_&N" references in gamedb.slt.

FH1 media/stringtables/EN.zip and FM4 Media/StringTables/EN.zip (LOC.zip: id placeholders) hold one
.str per table (Data_Car.str, List_CarMake.str, ...). Layout (after Doliman100's
010 template, _ref/ForzaTech-extraction-tools/patterns/str.bt):

    "LSB2", u8 flags (bit 0: big-endian), 3 bytes, u16 version, 2 bytes,
    u32 header size, u32 section count, u32 section offsets[count] (0 = none)
    section {u32 size, u32 count, ...}:
      0 strings: (count + 1) x {u16 hash, u32 offset}, then UTF-16 text at
                 offset * 2 from the end of the table
      1 ids:     count x {u16 hash, u16 line, u32 offset}, then ASCII ids
      2 comments, 3 hashes in file order (unused here)

A gamedb value "_&N" is N = table hash << 16 | string hash, both 16-bit
rotate-left-7 xor hashes of the lower-cased table name and string id (init
0xFFFF; FM2 used 0xFFFFFFFF, detected from the file).

    uv run dsff forza_strings out/cache/fh1/strings/Data_Car.str [--grep 370Z]
    uv run dsff forza_strings names fh1 NIS_370Z_10 BMW_M5_12
"""

from __future__ import annotations

import argparse
import sqlite3
import struct
import sys
from pathlib import Path

from dsfforza import REPO

STRING_FILES = ("Data_Car.str", "List_CarMake.str", "List_FamilyModel.str")
STRING_ZIP = "Media/StringTables/EN.zip"  # on FH1's disc and FM4's disc 1 (any case)
_PARSED_STR_FILES: dict[tuple[str, int, int], tuple[int, dict[int, tuple[str, str]]]] = {}
_PARSED_STR_FILES_MAX = 64


def _table_entry(name: str, data: bytes) -> tuple[int, dict[int, tuple[str, str]]]:
    table = parse(data)
    stem = name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    # Pick the hash version that reproduces the first id's hash.
    version = 1
    for h, (sid, _) in table.items():
        if sid:
            version = 1 if str_hash(sid, 1) == h else 0
            break
    return str_hash(stem, version), table


def _read_cached_str(path: Path, name: str) -> tuple[int, dict[int, tuple[str, str]]]:
    st = path.stat()
    key = (str(path.resolve()), st.st_size, st.st_mtime_ns)
    hit = _PARSED_STR_FILES.get(key)
    if hit is not None:
        return hit
    entry = _table_entry(name, path.read_bytes())
    if len(_PARSED_STR_FILES) >= _PARSED_STR_FILES_MAX:
        _PARSED_STR_FILES.clear()
    _PARSED_STR_FILES[key] = entry
    return entry


def str_hash(text: str, version: int = 1, bits: int = 16) -> int:
    mask = (1 << bits) - 1
    value = mask if version else 0xFFFFFFFF
    for ch in text.lower():
        value ^= ord(ch)
        value = ((value << 7) | (value >> (bits - 7))) & mask
    return value


def parse(data: bytes) -> dict[int, tuple[str, str]]:
    """{string hash: (id, text)}."""
    if data[:4] not in (b"LSB2", b"LSBL"):
        raise ValueError("not an LSB string table")
    e = ">" if data[:4] == b"LSB2" and data[4] & 1 else "<"
    base = 12 if data[:4] == b"LSB2" else 4
    _header_size, count = struct.unpack_from(e + "II", data, base)
    offsets = struct.unpack_from(f"{e}{count}I", data, base + 8)
    texts, ids = {}, {}
    if offsets[0]:
        o = offsets[0]
        _size, n = struct.unpack_from(e + "II", data, o)
        table = o + 8
        p = table + 6 * (n + 1)
        for i in range(n + 1):
            h, off = struct.unpack_from(e + "HI", data, table + 6 * i)
            start = p + off * 2
            end = start
            while end + 1 < len(data) and data[end : end + 2] != b"\0\0":
                end += 2
            texts[h] = data[start:end].decode("utf-16-be" if e == ">" else "utf-16-le", errors="replace")
    if len(offsets) > 1 and offsets[1]:
        o = offsets[1]
        _size, n = struct.unpack_from(e + "II", data, o)
        table = o + 8
        p = table + 8 * n
        for i in range(n):
            h, _, off = struct.unpack_from(e + "HHI", data, table + 8 * i)
            end = data.index(b"\0", p + off)
            ids[h] = data[p + off : end].decode("latin-1")
    return {h: (ids.get(h, ""), t) for h, t in texts.items()}


class Strings:
    """Resolve "_&N" references against a game's string tables."""

    def __init__(self, game: str, cache: Path | None = None, iso: Path | None = None, isos: list[Path] | None = None):
        self.tables: dict[int, dict[int, tuple[str, str]]] = {}
        folder = cache or (REPO / "out" / "cache" / game / "strings")
        missing = [f for f in STRING_FILES if not (folder / f).exists()]
        if missing:
            extract(game, folder, iso, isos)
        for name in STRING_FILES:
            path = folder / name
            if path.exists():
                th, table = _read_cached_str(path, name)
                self.tables[th] = table

    @classmethod
    def of(cls, files: dict[str, bytes]) -> Strings:
        """The tables given as {"Data_Car.str": bytes, ...} (a DLC pack's EN/ folder),
        nothing read from a disc or the cache."""
        strings = cls.__new__(cls)
        strings.tables = {}
        for name, data in files.items():
            strings.add(name, data)
        return strings

    def add(self, name: str, data: bytes) -> None:
        """Table `name` ("Data_Car.str") from its bytes; replaces a table of that name."""
        th, table = _table_entry(name, data)
        self.tables[th] = table

    def get(self, ref: str | None) -> str | None:
        if not ref or not str(ref).startswith("_&"):
            return ref
        n = int(str(ref)[2:])
        entry = self.tables.get(n >> 16, {}).get(n & 0xFFFF)
        return entry[1] if entry else None


def game_disc(game: str, iso: Path | None = None, isos: list[Path] | None = None) -> Path:
    """The disc image with `game`'s string tables (FH1's disc, FM4's disc 1): `iso`, checked
    by its content, or the one of `isos` (default assets/*.iso) whose default.xex says so,
    whatever the files are called. LookupError when the game's disc isn't there or `iso` is
    another disc."""
    from dsfforza.build import forza_roster

    game = game.upper()
    if iso is None:
        found = forza_roster.first_disc(isos, game)
        if found is None:
            where = "the given disc images" if isos is not None else f"the disc images in {REPO / 'assets'}"
            raise LookupError(f"no {game} disc among {where}")
        return found
    disc = forza_roster.identify(iso)
    if disc.game != game or disc.disc > 1:
        raise LookupError(f"{Path(iso).name} is {disc.where}, not the {game} disc with the string tables")
    return Path(iso)


def extract(game: str, folder: Path, iso: Path | None = None, isos: list[Path] | None = None) -> None:
    """The STRING_FILES of `game` into folder, from `iso` or the game's disc among `isos`
    (default assets/*.iso; game_disc)."""
    from dsfforza.formats.forzazip import ForzaZip
    from dsfforza.formats.xiso import XIso

    image = XIso(game_disc(game, iso, isos))
    try:
        z = ForzaZip(image.open(image.find(STRING_ZIP)))
        folder.mkdir(parents=True, exist_ok=True)
        for info in z.entries():
            if info.filename in STRING_FILES:
                (folder / info.filename).write_bytes(z.read(info))
    finally:
        image.close()


def car_names(
    game: str, media: list[str], gamedb: Path | None = None, iso: Path | None = None, isos: list[Path] | None = None
) -> dict[str, dict]:
    """{media: {make, display, model_short, family, year}} from Data_Car, List_CarMake, List_FamilyModel
    (the string tables from `iso`, the game's disc image (disc 1), else the game's disc
    among `isos` (default assets/*.iso), found by content)."""
    gamedb = gamedb or REPO / "out" / "cache" / game / "gamedb.slt"
    if not Path(gamedb).is_file():  # written by the build from the game's disc (port_car.extract_gamedb)
        raise LookupError(f"no {gamedb}")
    strings = Strings(game, iso=iso, isos=isos)
    db = sqlite3.connect(f"file:{Path(gamedb).as_posix()}?mode=ro", uri=True)
    try:
        return names_from([db], [strings], media)
    finally:
        db.close()


def _bulk_car_rows(dbs: list, wanted: set[str]) -> dict[str, tuple]:
    car_rows: dict[str, tuple] = {}
    for db in dbs:
        if len(car_rows) >= len(wanted):
            break
        try:
            rows = db.execute(
                "SELECT lower(MediaName), DisplayName, ModelShort, Year, MakeID, FamilyModelID FROM Data_Car"
            )
        except sqlite3.OperationalError:  # a pack database without Data_Car (the track pack's)
            continue
        for m_low, display, model_short, year, make_id, family_id in rows:
            if m_low in wanted and m_low not in car_rows:
                car_rows[m_low] = (display, model_short, year, make_id, family_id)
    return car_rows


def _bulk_id_map(dbs: list, sql: str, needed: set) -> dict:
    if not needed:
        return {}
    found: dict = {}
    for db in dbs:
        if len(found) >= len(needed):
            break
        try:
            rows = db.execute(sql)
        except sqlite3.OperationalError:
            continue
        for key, val in rows:
            if key in needed and key not in found:
                found[key] = val
    return found


def names_from(dbs: list, strings: list[Strings], media: list[str]) -> dict[str, dict]:
    """car_names over several databases and string tables, each looked up in order: a DLC
    pack's merge database and EN tables first, then the disc's (a pack's cars keep the
    disc's makers: Porsche's List_CarMake row is in the Porsche pack, Alfa Romeo's only on
    the disc). `dbs`: sqlite3 connections with Data_Car (the first that has the car gives
    its row), List_CarMake and List_FamilyModel."""
    if not media:
        return {}

    def text(ref):
        if not str(ref or "").startswith("_&"):
            return ref  # plain text (or none), as Strings.get gives it
        return next((found for table in strings if (found := table.get(ref)) is not None), None)

    car_rows = _bulk_car_rows(dbs, {name.lower() for name in media})
    if not car_rows:
        return {}

    makes = _bulk_id_map(
        dbs, "SELECT ID, DisplayName FROM List_CarMake", {row[3] for row in car_rows.values() if row[3] is not None}
    )
    families = _bulk_id_map(
        dbs,
        "SELECT Id, DisplayName FROM List_FamilyModel",
        {row[4] for row in car_rows.values() if row[4] is not None},
    )

    out = {}
    for name in media:
        row = car_rows.get(name.lower())
        if row is None:
            continue
        display, model_short, year, make_id, family_id = row
        out[name] = {
            "display": text(display),
            "model_short": text(model_short),
            "year": year,
            "make": text(makes.get(make_id) if make_id is not None else None),
            "family": text(families.get(family_id) if family_id is not None else None),
        }
    return out


def lookup_row(dbs: list, media: str):
    """(DisplayName, ModelShort, Year, MakeID, FamilyModelID) of the first Data_Car row named `media`."""
    for db in dbs:
        try:
            row = db.execute(
                "SELECT DisplayName, ModelShort, Year, MakeID, FamilyModelID FROM Data_Car "
                "WHERE lower(MediaName) = lower(?)",
                (media,),
            ).fetchone()
        except sqlite3.OperationalError:  # a pack database without Data_Car (the track pack's)
            continue
        if row:
            return row
    return None


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("target", help=".str file, or 'names'")
    parser.add_argument("rest", nargs="*", help="names: game (fh1/fm4) then media names")
    parser.add_argument("--grep")
    args = parser.parse_args(argv)
    if args.target == "names":
        for media, info in car_names(args.rest[0], args.rest[1:]).items():
            print(media, info)
        return
    for h, (sid, text) in sorted(parse(Path(args.target).read_bytes()).items()):
        if not args.grep or args.grep.lower() in (sid + text).lower():
            print(f"{h:04X} {sid} = {text!r}")


if __name__ == "__main__":
    sys.exit(main())
