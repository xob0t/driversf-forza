"""Localized vehicle strings, stock model matching and Forza names."""

from __future__ import annotations

import copy
import struct
from pathlib import Path

from dsfforza import REPO
from dsfforza.formats import chnk
from dsfforza.formats.vehicle_mesh import child, payload

from .tables import append_patch, vanilla_file

VEHICLE_STATS_LUA = REPO / "out" / "lua-src" / "LuaScripts.copy" / "vehiclestats" / "vehiclestats.lua"


# --- names: Locale/<language>/global.fchunk and vehicleStats ------------------------------
#
# global.fchunk SPOO/NONR/SLRR: SLRH {u32 count, ...}, SLRC count x {u32 byte
# offset into SLRS, u32 string id} (ids ascending), SLRS UTF-16 strings, each
# 0-terminated. "ID:242768" in Lua is string 242768 ("NISSAN").


_STRINGS_CACHE: dict[tuple[str, int, int], dict[int, str]] = {}


def read_strings(path: Path | None = None) -> dict[int, str]:
    import os

    path = path or vanilla_file("Locale/English/global.fchunk")
    st = path.stat()
    key = (os.path.normcase(str(path.resolve())), st.st_size, st.st_mtime_ns)
    hit = _STRINGS_CACHE.get(key)
    if hit is not None:
        return dict(hit)
    with path.open("rb") as stream:
        root = chnk.read_chunk(stream, 0)
        slrr = child(child(root.entries[0], "NONR"), "SLRR")
        lookup, text = payload(stream, child(slrr, "SLRC")), payload(stream, child(slrr, "SLRS"))
    out: dict[int, str] = {}
    tlen = len(text)
    decoded = text[: tlen & ~1].decode("utf-16-le")
    for offset, sid in struct.iter_unpack("<II", lookup[: len(lookup) & ~7]):
        if (offset & 1) == 0:
            c0 = offset >> 1
            c1 = decoded.find("\0", c0)
            out[sid] = decoded[c0:] if c1 < 0 else decoded[c0:c1]
        else:
            end = offset
            while end + 1 < tlen and text[end : end + 2] != b"\0\0":  # bounded: the last string may lack its 0
                end += 2
            out[sid] = text[offset:end].decode("utf-16-le")
    if len(_STRINGS_CACHE) >= 8:
        _STRINGS_CACHE.clear()
    _STRINGS_CACHE[key] = out
    return dict(out)


# New strings for ported makers and models: IDs from here up (vanilla IDs run
# 36190 to 249144 in global.fchunk and loc.sp), "ID:<n>" in vehicleStats.
FIRST_STRING_ID = 700000
# One-character strings of the 16-bit badge glyphs, GLYPH_STRING_BASE + code
# (= mod_hud.cpp kGlyphStringBase): dsfcars.asi writes "ID:<n>" into the garage
# maker list for a maker with a ManufacturerGlyph, and the renderer draws the
# localised (UTF-16) string, which can hold a code past 0xFF (gui-assets.md,
# "Maker list logos").
GLYPH_STRING_BASE = 900000


def glyph_strings(codes) -> dict[int, str]:
    """{string id: the one-character text} for 16-bit glyph codes."""
    return {GLYPH_STRING_BASE + code: chr(code) for code in codes}


def add_strings(source: Path, out: Path, texts: dict[int, str]) -> dict:
    """Write a copy of a Locale global.fchunk with `texts` (id -> text) added:
    SLRC gains {byte offset, id} rows (kept sorted by id), SLRS the UTF-16
    texts, SLRH its count; the package is appended and the root row retargeted
    (append_patch), so no vanilla byte moves."""
    with source.open("rb") as raw_stream, chnk.mapped_view(raw_stream) as stream:
        root = chnk.read_chunk(stream, 0)
        index = next(i for i, e in enumerate(root.entries) if e.tag == "SPOO")
        spoo = copy.deepcopy(root.entries[index])
        slrr = child(child(spoo, "NONR"), "SLRR")
        head, lookup, text = (bytearray(payload(stream, child(slrr, t))) for t in ("SLRH", "SLRC", "SLRS"))
        data = bytearray(source.read_bytes())
    rows = [struct.unpack_from("<II", lookup, 8 * i) for i in range(len(lookup) // 8)]
    existing = {sid for _, sid in rows}
    for sid, value in sorted(texts.items()):
        if sid in existing:
            raise ValueError(f"string id {sid} already in {source}")
        rows.append((len(text), sid))
        text += value.encode("utf-16-le") + b"\0\0"
    rows.sort(key=lambda r: r[1])
    struct.pack_into("<I", head, 0, len(rows))
    child(slrr, "SLRH").payload = bytes(head)
    child(slrr, "SLRC").payload = b"".join(struct.pack("<II", *r) for r in rows)
    child(slrr, "SLRS").payload = bytes(text)
    data = append_patch(source, data, root, {index: spoo}, [])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return {"strings": len(texts), "total": len(rows)}


def vanilla_stats() -> dict[int, dict]:
    """vehicleStats.lua (decompiled vanilla copy) as {id: {field: value}} (game_data.read_vehiclestats);
    {} when the copy is missing (require_vanilla_stats says so instead)."""
    if not VEHICLE_STATS_LUA.exists():
        return {}
    from dsfforza.game import game_data

    return game_data.read_vehiclestats(VEHICLE_STATS_LUA)


def require_vanilla_stats() -> None:
    """Stop when the decompiled vanilla vehicleStats is missing: without it vanilla_codes finds no
    vanilla maker or model, so every car would get a new badge glyph and name string in place of
    the vanilla badge and plate of a maker DSF has (issue #544). game_data prepare writes it."""
    if not VEHICLE_STATS_LUA.exists():
        raise SystemExit(
            f"{VEHICLE_STATS_LUA} is missing, so the vanilla makers and models can't be told apart from"
            " new ones. Make it with `uv run dsff game_data prepare` (or run install.cmd once), then"
            " run this again."
        )


def vanilla_codes(strings: dict[int, str]) -> tuple[dict, dict]:
    """({MAKE: (Manufacturer code, ManufacturerName)}, {(MAKE, MODEL): (Model code, ModelName)})
    from the vanilla vehicleStats, names upper-cased as the strings are."""
    makes, models = {}, {}
    for fields in vanilla_stats().values():
        try:
            mf_id, mo_id = fields["ManufacturerName"], fields["ModelName"]
            make = strings.get(int(mf_id.split(":")[1]), "").upper()
            model = strings.get(int(mo_id.split(":")[1]), "").upper()
            makes.setdefault(make, (int(fields["Manufacturer"]), mf_id))
            models.setdefault((make, model), (int(fields["Model"]), mo_id))
        except (KeyError, ValueError, IndexError):
            continue
    return makes, models


def _normalize_model_name(text: str) -> str:
    """Fold a model name for stock-plate matching: uppercase, NFD-strip combining
    diacritics, and keep only alphanumeric characters (spacing, punctuation and
    accent differences like 'MURCIÉLAGO LP 670-4 SV' vs 'MURCIÉLAGO LP670-4 SV',
    'CTR YELLOWBIRD' vs 'CTR YELLOW BIRD', 'CORVETTE ZR-1' vs 'CORVETTE ZR1',
    and 'TT RS COUPE' vs 'TT RS COUPÉ' collapse to one key; issue #106)."""
    import unicodedata

    return "".join(
        ch for ch in unicodedata.normalize("NFD", text.upper()) if unicodedata.category(ch) != "Mn" and ch.isalnum()
    )


def normalized_models(models: dict) -> dict[tuple[str, str], tuple[int, str]]:
    """{(MAKE, _normalize_model_name(MODEL)): (Model code, ModelName)} for unambiguous
    entries of `models`. Entries that collide on a normalized key with different
    stock values are omitted so fallback lookup never picks arbitrarily."""
    index: dict[tuple[str, str], tuple[int, str] | None] = {}
    for (make, model), value in models.items():
        norm = _normalize_model_name(model)
        if not norm:
            continue
        key = (make, norm)
        if key not in index:
            index[key] = value
        elif index[key] != value:
            index[key] = None
    return {k: v for k, v in index.items() if v is not None}


def stock_model(
    models: dict,
    make: str,
    text: str | None,
    normalized: dict[tuple[str, str], tuple[int, str]] | None = None,
) -> tuple[int, str] | None:
    """Look up a vanilla `(Model code, ModelName)` under `make`: exact `(make, text)`
    first, then an unambiguous same-maker match via `_normalize_model_name`."""
    if not text:
        return None
    hit = models.get((make, text))
    if hit is not None:
        return hit
    norm = _normalize_model_name(text)
    if not norm:
        return None
    if normalized is None:
        normalized = normalized_models(models)
    return normalized.get((make, norm))


def pretty_model(model: str) -> str:
    """ "SkylineGTR" -> "SKYLINE GTR" (media names run words together)."""
    import re

    return re.sub(r"(?<=[a-z])(?=[A-Z0-9])|(?<=[A-Z])(?=[A-Z][a-z])", " ", model).upper().strip()


_FORZA_CAR_IDS: dict[tuple[str, int, int], dict[str, int]] = {}


def _forza_car_id_map() -> dict[str, int]:
    """Batch-load `{lower(MediaName): Id}` from FH1's gamedb once per file version."""
    import os
    import sqlite3

    db_path = REPO / "out" / "cache" / "fh1" / "gamedb.slt"
    if not db_path.exists():
        return {}
    st = db_path.stat()
    key = (os.path.normcase(str(db_path.resolve())), st.st_size, st.st_mtime_ns)
    hit = _FORZA_CAR_IDS.get(key)
    if hit is not None:
        return hit
    db = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        rows = db.execute("SELECT lower(MediaName), Id FROM Data_Car WHERE MediaName IS NOT NULL").fetchall()
    finally:
        db.close()
    mapping: dict[str, int] = {}
    for name, cid in rows:
        mapping.setdefault(name, cid)
    if len(_FORZA_CAR_IDS) >= 4:
        _FORZA_CAR_IDS.clear()
    _FORZA_CAR_IDS[key] = mapping
    return mapping


def forza_car_id(media: str) -> int | None:
    return _forza_car_id_map().get(media.lower())


# Forza maker names (List_CarMake, upper-case) that are the same badge in DSF.
MAKE_ALIASES = {
    # Disc/media fallbacks and legacy packages vs List_CarMake and DSF's
    # localized ManufacturerName strings (research/garage.md, #1320).
    "POR": "PORSCHE",
    "LIN": "LINCOLN",
    "TES": "TESLA",
    "CITROEN": "CITROËN",
    "ALFA": "ALFA ROMEO",
    "ALFAROMEO": "ALFA ROMEO",
    "ASTON": "ASTON MARTIN",
    "ASTONMARTIN": "ASTON MARTIN",
    "MERCEDESBENZ": "MERCEDES-BENZ",
    "SRT": "DODGE",
    "VIPER": "DODGE",
    "VW": "VOLKSWAGEN",
    "MERCEDES": "MERCEDES-BENZ",
    "LANDROVER": "LAND ROVER",
    "GMC TRUCK": "GMC",
    "GMCTRUCK": "GMC",
}


def dsf_make(make: str, model: str = "") -> str:
    """Forza maker -> DSF maker key (upper-case, as DSF's strings). DSF has no
    Mercedes-Benz or Chrysler badge (its SLR is under McLaren, "mercades" in
    Picture1), so those stay their own makers except where DSF files the model
    under another badge: SLR McLaren -> MCLAREN, Range Rover -> RANGE ROVER,
    SRT (Viper) -> DODGE."""
    key = make.upper().strip()
    key = MAKE_ALIASES.get(key.replace(" ", ""), MAKE_ALIASES.get(key, key))
    m = model.upper()
    if key == "MERCEDES-BENZ" and "MCLAREN" in m:
        return "MCLAREN"
    if key == "LAND ROVER" and "RANGE ROVER" in m:
        return "RANGE ROVER"
    return key


def car_texts(cars: list[dict], isos: list[Path] | None = None) -> dict[str, dict]:
    """{media: {make, model, family, year}}: Forza's own names (Data_Car
    DisplayName, List_CarMake, List_FamilyModel via src/dsfforza/formats/forza_strings.py,
    from `isos`, else assets/*.iso, found by title whatever the files are called; an FM4 DLC
    car's from its pack, fm4_dlc.car_names), upper-cased; media-name guesses where a game has
    no entry (its disc or pack is missing)."""
    from dsfforza.build.port_car import make_model

    out = {}
    by_game: dict[str, list[str]] = {}
    for car in cars:
        by_game.setdefault(str(car.get("game", "FH1")).lower(), []).append(car["media"])
    found: dict[str, dict] = {}
    try:
        from dsfforza.formats import forza_strings

        for game, media in by_game.items():
            for other in [game] + [g for g in ("fh1", "fm4") if g != game]:
                missing = [m for m in media if m not in found]
                if not missing:
                    break
                try:
                    names = forza_strings.car_names(other, missing, isos=isos)
                    found.update({k: v for k, v in names.items() if v.get("display")})
                except LookupError:  # that game's disc (or its gamedb) isn't there
                    continue
                except Exception as error:  # noqa: BLE001 - printed; names then come from the media names
                    print(f"warning: {other.upper()} car names: {type(error).__name__}: {error}")
                    continue
        missing = [car["media"] for car in cars if car["media"] not in found]
        if missing:  # FM4 DLC cars: their packs' own names (no disc has their rows)
            from dsfforza.build import fm4_dlc

            try:
                found.update({k: v for k, v in fm4_dlc.car_names(missing, isos).items() if v.get("display")})
            except Exception as error:  # noqa: BLE001 - printed; names then come from the media names
                print(f"warning: FM4 DLC car names: {type(error).__name__}: {error}")
    except ImportError:
        pass
    for car in cars:
        media = car["media"]
        make, model = make_model(media)
        info = found.get(media, {})
        name = (info.get("display") or pretty_model(model)).upper().strip()
        family = (info.get("family") or "").upper().strip()
        out[media] = {
            "make": (info.get("make") or make).upper(),
            "model": name,
            "family": family if family and family != "NONE" else None,
            "year": info.get("year"),
        }
    return out
