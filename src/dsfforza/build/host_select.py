"""Pick the vanilla DSF vehicle a ported Forza car is built on (port_car --host auto).

The host supplies the hierarchy, handling base and VSCT record. Conversion
adapts its parts, hinges, collision and lights, and normally replaces the
paint and engine recordings. The host also provides fallback sound and
cockpit data. See research/hosts.md and research/host-free.md.

Ranking, per vanilla host (scores add up; reasons are printed):

1. Identity: the same model (make and model name, year within 4) +60, the same
   model family (Skyline R32 -> Skyline R33, Raptor -> F-150) +30, same make +6.
2. Engine, for the sound: cylinder count, layout (V/I/flat/W), aspiration
   (natural, turbo, supercharged, diesel, electric) and peak power, from
   vehicleStats (Lua) on the DSF side and gamedb.slt Data_Car on the Forza side.
3. Body, for hierarchy, collision and cockpit: body class (sedan, coupe,
   convertible, hatch, wagon, muscle, supercar, SUV, pickup, van) and door
   count (UPVH door records).
4. Size: wheelbase and track (UPVH hubs), length and height (MODL part 0
   box), mass (VO3D p0).
5. Drivetrain and era (vehicleStats Year).

Excluded: cop, taxi, emergency, tow, rig, trailer, security-van and Tanner
entries (VSCT category byte) unless --allow-special, and every host the
converter can't use (not 4 wheels, no steering marker/hinge, no _Interior
material, no Chassis/Lights materials in the full or exterior entry, missing
vertex-buffer strides, wheel parts it can't find). Drift and rally variants
of a vanilla car get a penalty so the civilian one wins.

    uv run dsff host_select rank NIS_370Z_10 BMW_M5_12 NIS_SkylineGTR_93@fm4 [--top 8]
    uv run dsff host_select survey --tsv research/hosts.tsv     # the vanilla fleet as hosts
    uv run dsff host_select roster --tsv out/host-picks.tsv  # every Forza car, odd picks flagged

The survey of the vanilla archive is cached in out/cache/host-survey.json.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import hashlib
import json
import math
import os
import re
import sqlite3
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

from dsfforza import REPO
from dsfforza.game import game_paths

DEFAULT_LUA = REPO / "out" / "lua-src" / "LuaScripts" / "vehiclestats" / "vehiclestats.lua"


def default_gamedbs() -> dict[str, Path]:
    """out/db's gamedbs (dsff game_data prepare); FM4's with the DLC packs' rows when written
    (fm4_dlc.gamedb_path)."""
    from dsfforza.build import fm4_dlc

    return {game: fm4_dlc.gamedb_path(game) for game in ("FH1", "FM4")}


SURVEY_CACHE = REPO / "out" / "cache" / "host-survey.json"
SURVEY_VERSION = 8

# VSCT record, last byte: vehicle category (research/hosts.md). Not a bit mask:
# the Desanne's three entries are 0x10 civilian saloon, 0x02 cop, 0x04 taxi.
CATEGORIES = {
    0x00: "security van",
    0x01: "fire truck",
    0x02: "cop",
    0x03: "ambulance",
    0x04: "taxi",
    0x05: "rig",
    0x06: "trailer",
    0x07: "truck",
    0x08: "tow truck",
    0x09: "limousine",
    0x0A: "bus",
    0x0B: "pickup",
    0x0C: "70s muscle",
    0x0D: "modern muscle",
    0x0E: "van",
    0x0F: "SUV",
    0x10: "saloon",
    0x11: "mini car",
    0x12: "super car",
    0x13: "sports car",
    0x14: "drift car",
    0x15: "rally/buggy",
    0x16: "classic",
    0x17: "off-roader",
    0x18: "Tanner",
}
SPECIAL_CATEGORIES = {0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x08, 0x18}
HEAVY_CATEGORIES = {0x07, 0x0A}

FRONT_DOOR_ROLES = {31, 32}
REAR_DOOR_ROLES = {52, 53, 54, 55}

# Forza make code -> name as it appears in DSF model names / vehicleStats pictures.
MAKE_NAMES = {
    "ACU": "acura",
    "ALF": "alfa_romeo",
    "AMC": "amc",
    "AST": "aston_martin",
    "AUD": "audi",
    "BEN": "bentley",
    "BMW": "bmw",
    "BUG": "bugatti",
    "BUI": "buick",
    "CAD": "cadillac",
    "CHE": "chevrolet",
    "CHR": "chrysler",
    "DOD": "dodge",
    "DEL": "dmc",
    "FER": "ferrari",
    "FIA": "fiat",
    "FOR": "ford",
    "GMC": "gmc",
    "HUM": "hummer",
    "JAG": "jaguar",
    "JEE": "jeep",
    "LAM": "lamborghini",
    "LAN": "lancia",
    "LR": "range_rover",
    "MAS": "maserati",
    "MCL": "mclaren",
    "MER": "mercedes",
    "NIS": "nissan",
    "OLD": "oldsmobile",
    "PAG": "pagani",
    "PLY": "plymouth",
    "PON": "pontiac",
    "RUF": "ruf",
    "SHE": "shelby",
    "VIP": "dodge",
    "VW": "volkswagen",
    "LIN": "lincoln",
    "HUD": "hudson",
}
MAKE_ALIASES = {
    "mercades": "mercedes",
    "land_rover": "range_rover",
    "amc_hudson": "hudson",
    "chrysler": "dodge",
    "plymouth": "dodge",
    "shelby": "ford",
}  # same-group sounds
# Model-name aliases (normalised, lowercase alphanumerics), applied to both sides.
MODEL_ALIASES = {
    "challanger": "challenger",
    "sirocco": "scirocco",
    "svtraptor": "f150raptor",
    "raptor": "f150raptor",
    "f150supercrew": "f150",
    "gtr": "gtr",
    "skylinegtr": "skyline",
    "corvettezr1": "corvette",
    "corvettez06": "corvette",
    "transam": "firebird",
    "firebirdtransam": "firebird",
    "cuda426": "barracuda",
    "cuda": "barracuda",
}

MUSCLE_WORDS = (
    "camaro",
    "mustang",
    "challenger",
    "charger",
    "firebird",
    "transam",
    "gto",
    "chevelle",
    "cuda",
    "barracuda",
    "torino",
    "cutlass",
    "superbee",
    "roadrunner",
    "nova",
    "boss",
    "mach1",
)
# Pickups: model-name prefixes (normalised), plus a few words anywhere. "raptor" alone is not one:
# SAL_S5SRaptor_10 is the Saleen S5S Raptor supercar; only Ford's SVT Raptor is an F-150.
PICKUP_PREFIXES = (
    "ram",
    "f150",
    "f250",
    "f350",
    "svtraptor",
    "syclone",
    "elcamino",
    "silverado",
    "tacoma",
    "tundra",
    "c10",
    "ranchero",
    "s331",
    "hilux",
)
PICKUP_WORDS = ("supercab", "supercrew", "pickup", "superduty")
VAN_PREFIXES = (
    "express",
    "savana",
    "vandura",
    "transit",
    "econoline",
    "caravan",
    "odyssey",
    "sienna",
    "microbus",
    "camper",
    "type2",
    "kombi",
    "multivan",
    "eurovan",
)
VAN_CODES = {"MER": ("sprinter",), "DOD": ("sprinter",)}
VAN_WORDS = ("cargo",)
WAGON_WORDS = (
    "avant",
    "wagon",
    "estate",
    "touring",
    "sportwagon",
    "xc70",
    "allroad",
    "vistacruiser",
    "shootingbrake",
    "variant",
)
HEAVY_MAKES = ("BUS", "KEN", "PET", "MAC", "FRE", "INT")  # Forza's bus and truck "makes" (FH1 BUS_TOUR, KEN_T440)
SUV_WORDS = (
    "rangerover",
    "escalade",
    "touareg",
    "jeep",
    "wrangler",
    "hummer",
    "blazer",
    "cayenne",
    "grandcherokee",
    "rav4",
    "explorer",
    "durango",
    "yukon",
    "tahoe",
    "suburban",
    "4runner",
    "landcruiser",
    "pathfinder",
    "xc70",
    "xc90",
    "h1alpha",
    "h3",
)
SUV_CODES = {
    "BMW": ("x5", "x6"),
    "AUD": ("q5", "q7"),
    "MER": ("ml", "gl"),
    "POR": ("cayenne",),
    "VOL": ("xc",),
    "HON": ("crv",),
}  # make -> model prefixes
CONVERTIBLE_WORDS = ("convertible", "volante", "spyder", "spider", "roadster", "cabrio", "speedster")

# Forza Data_Car.FamilyBodyID -> body class (labels are string IDs; classes read off the cars in
# each family, research/hosts.md). 12+ are race cars. FH1's family 1 is a catch-all (Corolla,
# Camry, A4 Avant, RAV4, F-350, Express van, tour bus, Kenworth truck): no class, decided by
# name and size (_forza_body).
FORZA_FAMILY = {
    2: "hatch",
    3: "hatch",
    4: "hatch",
    5: "hatch",
    6: "suv",
    7: "sedan",
    8: "convertible",
    9: "convertible",
    10: "coupe",
    11: "supercar",
    12: "race",
    13: "race",
    14: "race",
    15: "race",
    16: "race",
    17: "race",
    18: "race",
    19: "race",
    20: "race",
    21: "race",
    22: "race",
}

# FH4 repurposed Data_Car.FamilyBodyID into 46 Horizon division IDs (with 418 cars set to
# 1 = "None") and moved car classification into CarBuckets / Data_Car_Buckets (757/759
# player cars; the remaining 2 are E3 McLaren Senna variants with CarBucket=0).
# Values read directly from fh4_gamedb.slt CarBuckets (Id -> Name).
FH4_CAR_BUCKETS = {
    11: "supercar",  # Modern Supercars
    12: "supercar",  # Retro Supercars
    13: "supercar",  # Hypercars
    14: "sedan",  # Retro Saloons
    16: "van",  # Vans and Utility (pickup/van names override first in _forza_body)
    17: "coupe",  # Retro Sports Cars
    18: "coupe",  # Modern Sports Cars
    19: "sedan",  # Super Saloons
    20: "race",  # Classic Racers
    21: "hatch",  # Cult Cars
    22: "coupe",  # Rare Classics
    23: "hatch",  # Hot Hatch
    24: "hatch",  # Retro Hot Hatch
    25: "hatch",  # Super Hot Hatch
    26: "race",  # Extreme Track Toys
    28: "muscle",  # Classic Muscle
    29: "coupe",  # Rods and Customs
    30: "muscle",  # Retro Muscle
    31: "muscle",  # Modern Muscle
    32: "coupe",  # Retro Rally
    33: "coupe",  # Classic Rally
    34: "race",  # Rally Monsters
    35: "sedan",  # Modern Rally
    36: "coupe",  # GT Cars
    37: "supercar",  # Super GT
    38: "suv",  # Extreme Offroad
    39: "suv",  # Sports Utility Heroes
    40: "suv",  # Offroad
    41: "suv",  # Offroad Buggies
    42: "coupe",  # Classic Sports Cars
    43: "supercar",  # Track Toys
    44: "race",  # Vintage Racers
    45: "truck",  # Trucks
}

# Body class similarity (symmetric; 1 on the diagonal).
BODY_SIMILAR = {
    ("coupe", "muscle"): 0.6,
    ("coupe", "supercar"): 0.5,
    ("coupe", "convertible"): 0.6,
    ("coupe", "sedan"): 0.35,
    ("coupe", "hatch"): 0.35,
    ("coupe", "race"): 0.5,
    ("supercar", "race"): 0.7,
    ("sedan", "wagon"): 0.7,
    ("sedan", "hatch"): 0.4,
    ("sedan", "muscle"): 0.3,
    ("hatch", "wagon"): 0.4,
    ("muscle", "convertible"): 0.35,
    ("supercar", "convertible"): 0.35,
    ("suv", "pickup"): 0.5,
    ("suv", "van"): 0.4,
    ("suv", "wagon"): 0.3,
    ("pickup", "van"): 0.3,
    ("van", "truck"): 0.4,
    ("van", "bus"): 0.3,
    ("bus", "truck"): 0.4,
}


_RE_NON_ALNUM = re.compile(r"[^a-z0-9]")
_RE_ENGINE = re.compile(r"([VLHWI])\s*(\d+)\s*(.*)")
_RE_UNLICENSED = re.compile(r"^unlicensed_")
_RE_PIC_SUFFIX = re.compile(r"_(civ|cop|taxi|drift|rally|tow|old|onew|ambulance)$")
_RE_YEAR4 = re.compile(r"(19|20)\d\d")
_RE_DRIFT_RALLY = re.compile(r"_(drift|rally)$", re.I)
_RE_GLASS_LEFT = re.compile(r"glassl[fmr]")
_SORTED_MAKE_NAMES = tuple(sorted(set(MAKE_NAMES.values()) | set(MAKE_ALIASES), key=len, reverse=True))


def norm(text: str) -> str:
    return _RE_NON_ALNUM.sub("", text.lower())


def body_similarity(a: str, b: str) -> float:
    if a == b:
        return 1.0
    return BODY_SIMILAR.get((a, b), BODY_SIMILAR.get((b, a), 0.0))


# --- engine descriptions ---------------------------------------------------------------


@dataclass
class Engine:
    cylinders: int | None  # 0 = electric
    layout: str | None  # V, I, F (flat), W, R (rotary), E (electric)
    aspiration: str  # na, turbo, sc, diesel, electric
    power_kw: float | None

    def text(self) -> str:
        if self.layout == "E":
            return "electric"
        cyl = f"{self.layout or '?'}{self.cylinders or '?'}"
        return (
            cyl
            + ("" if self.aspiration == "na" else f" {self.aspiration}")
            + (f" {self.power_kw:.0f} kW" if self.power_kw else "")
        )


@functools.lru_cache(maxsize=512)
def _dsf_engine_cached(cylinders_raw: str, power_raw) -> Engine:
    text = cylinders_raw.strip()
    power = _float(power_raw)
    if text.lower().startswith("electric"):
        return Engine(0, "E", "electric", power)
    m = _RE_ENGINE.match(text)
    if not m:
        return Engine(None, None, "na", power)
    layout = {"L": "I", "H": "F"}.get(m.group(1), m.group(1))
    rest = m.group(3).lower()
    aspiration = "na"
    if rest.strip() == "td" or "diesel" in rest:
        aspiration = "diesel"
    elif "turbo" in rest:
        aspiration = "turbo"
    elif "s/c" in rest:
        aspiration = "sc"
    return Engine(int(m.group(2)), layout, aspiration, power)


def dsf_engine(stats: dict) -> Engine:
    """vehicleStats Cylinders ("V8 S/Chgr", "L6 TD", "H6 BiTurbo", "Electric") and PowerMetric (kW)."""
    return _dsf_engine_cached(stats.get("Cylinders", ""), stats.get("PowerMetric"))


def _float(value) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def engine_score(host: Engine, car: Engine) -> tuple[float, list[str]]:
    """Up to 30 points: how alike the two engines (and so the sounds) should be."""
    score, why = 0.0, []
    if car.layout == "E" or host.layout == "E":
        if car.layout == host.layout:
            return 30.0, ["both electric"]
        return 0.0, []
    if car.cylinders and host.cylinders:
        diff = abs(car.cylinders - host.cylinders)
        pts = 12 if diff == 0 else 5 if diff <= 2 else 0
        score += pts
        if pts:
            why.append(f"{host.cylinders} cylinders" + ("" if diff == 0 else f" (car {car.cylinders})"))
    if car.layout and host.layout:
        if car.layout == host.layout:
            score += 5
            why.append(f"{host.layout} layout")
        elif {car.layout, host.layout} == {"V", "W"}:
            score += 3
    if car.aspiration == host.aspiration:
        score += 5
        if car.aspiration != "na":
            why.append(car.aspiration)
    elif {car.aspiration, host.aspiration} == {"turbo", "sc"}:
        score += 2
    if car.power_kw and host.power_kw:
        ratio = abs(math.log(car.power_kw / host.power_kw))
        pts = 8 * max(0.0, 1 - ratio / math.log(2))
        score += pts
        if pts >= 4:
            why.append(f"{host.power_kw:.0f} kW")
    return score, why


# --- the vanilla fleet ----------------------------------------------------------------


def _dsf_body(cls: str, model: str) -> str:
    n = norm(model)
    if any(w in n for w in ("elcamino",)):
        return "pickup"
    if any(w in n for w in ("camper", "caravan", "boxvan", "courier")):
        return "van"
    if any(w in n for w in ("avant", "vistacruiser")):
        return "wagon"
    if any(w in n for w in CONVERTIBLE_WORDS) or "cobra427" in n or "solstice" in n:
        return "convertible"
    body = next(
        (
            b
            for prefix, b in (
                ("Luxury Saloon", "sedan"),
                ("Saloon", "sedan"),
                ("Sports Coupe", "coupe"),
                ("Sports Car", "coupe"),
                ("Super Car", "supercar"),
                ("70's Muscle", "muscle"),
                ("70s Muscle", "muscle"),
                ("Modern Muscle", "muscle"),
                ("Tanner", "muscle"),
                ("Mini Car", "hatch"),
                ("SUV", "suv"),
                ("Pick Up", "pickup"),
                ("Van", "van"),
                ("Prison Van", "van"),
                ("Security Van", "van"),
                ("Truck", "truck"),
                ("Bus", "bus"),
                ("Buggy", "buggy"),
                ("Rally", "coupe"),
                ("DriftCar", "coupe"),
                ("Classic", "coupe"),
                ("Old", "sedan"),
                ("Cop Car", "sedan"),
                ("Taxi", "sedan"),
            )
            if cls.startswith(prefix)
        ),
        "sedan",
    )
    if any(w in n for w in SUV_WORDS):
        return "suv"
    if body in ("coupe", "sedan") and any(w in n for w in ("pacer", "beetle", "volt")):
        return "hatch"
    if any(w in n for w in ("jalpa", "miura", "countach")):
        return "supercar"
    return body


_SURVEY_MEMO: dict[tuple[str, str, int], list[dict]] = {}


def survey(
    dsf: Path | None = None, lua: Path | None = DEFAULT_LUA, cache: Path | None = SURVEY_CACHE, refresh: bool = False
) -> list[dict]:
    """One record per vanilla base vehicle: identity, category, engine (vehicleStats),
    hierarchy facts (UPVH), size, VO3D mass, sound (VSRT), and what the converter
    needs (problems: why it can't be a host). Cached by archive size and mtime."""
    import contextlib

    dsf = game_paths.vanilla(Path(dsf) if dsf else None, quiet=True)  # not an installed dsfforza archive (its ports)
    stat = dsf.stat()
    # Not the path: the same archive is read from the game folder or its dsfcars-backup copy
    # (handling_dsf.load_fleet).
    key = f"{SURVEY_VERSION}:{stat.st_size}:{int(stat.st_mtime)}:" + (
        f"{lua.stat().st_size}" if lua and lua.exists() else "-"
    )
    if cache and cache.exists() and not refresh:
        cache_path = str(cache)
        try:
            cache_mtime = cache.stat().st_mtime_ns
        except OSError:
            cache_mtime = -1
        memo_key = (cache_path, key, cache_mtime)
        if memo_key in _SURVEY_MEMO:
            return _SURVEY_MEMO[memo_key]
        try:
            data = json.loads(cache.read_text())
        except (OSError, ValueError):  # cut short: survey again
            data = {}
        if data.get("key") == key:
            _SURVEY_MEMO.clear()
            _SURVEY_MEMO[memo_key] = data["hosts"]
            return data["hosts"]
    hosts = _survey(dsf, lua if lua and lua.exists() else None)
    if cache:
        # Atomic: port_batch workers (and other builds sharing out/cache) read it meanwhile.
        from dsfforza.build._fs import write_atomic

        cache.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(cache, json.dumps({"key": key, "hosts": hosts}, indent=0).encode(), keep_if_locked=True)
        with contextlib.suppress(OSError):
            _SURVEY_MEMO.clear()
            _SURVEY_MEMO[(str(cache), key, cache.stat().st_mtime_ns)] = hosts
    return hosts


def _survey(dsf: Path, lua: Path | None) -> list[dict]:
    from dsfforza.build import clone_vehicle as cv
    from dsfforza.build import handling
    from dsfforza.convert import cockpit, forza2dsf
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.formats import upvh
    from dsfforza.formats.chnk import read_root
    from dsfforza.formats.vehicle_mesh import child, payload
    from dsfforza.formats.vehicles import expand, parse_binf, parse_vsct

    stats = handling.lua_stats(lua) if lua else {}
    out = []
    with dsf.open("rb") as stream:
        root = read_root(stream)
        entries = root.entries
        records = cv.sslp_records(stream, entries)
        nonr = child(next(e for e in entries if e.tag == "SSIC"), "NONR")
        vsct = parse_vsct(payload(stream, child(nonr, "VSCT")))
        binf = parse_binf(payload(stream, next(e for e in entries if e.tag == "BINF")))
        by_id = {sid: index for sid, index, _ in records}
        for sid, index, kind in sorted(records):
            if kind != 0:
                continue
            vehc = [by_id.get(sid + k) for k in cv.KIND_OFFSETS]
            name, fields = vsct.get(sid, ("?", ()))
            model = _pick_model(expand(name, binf), stats.get(sid, {}))
            st = stats.get(sid, {})
            rec = {
                "id": sid,
                "vehc": vehc,
                "class": entries[index].name,
                "model": model,
                "vsct": list(fields),
                "category": fields[-1] if fields else None,
                "stats": {
                    k: st[k]
                    for k in (
                        "Year",
                        "Cylinders",
                        "Drivetrain",
                        "PowerMetric",
                        "WeightMetric",
                        "Picture1",
                        "Manufacturer",
                        "Model",
                    )
                    if k in st
                },
                "problems": [],
            }
            rec["category_name"] = CATEGORIES.get(
                rec["category"], f"{rec['category']:#x}" if rec["category"] is not None else "?"
            )
            rec["body"] = _dsf_body(rec["class"], model + " " + st.get("Picture1", ""))
            if rec["category"] in HEAVY_CATEGORIES:  # GMC C5500 is "Van 07" but a medium truck
                rec["body"] = "bus" if rec["category"] == 0x0A else "truck"
            if any(w in norm(model) for w in ("viper", "corvettezr1", "corvettez06")):
                rec["body"] = "supercar"
            problems = rec["problems"]
            if None in vehc:
                problems.append("missing interior or exterior entry")
                out.append(rec)
                continue
            full, interior, exterior = (entries[i] for i in vehc)
            fnonr = child(full, "NONR")
            tags = {c.tag: c for c in fnonr.children}
            # Hierarchy
            h = upvh.parse(payload(stream, tags["UPVH"]))
            hubs = [w[:3] for w in h.vec4s("wheels")]
            rec["wheels"] = len(hubs)
            if len(hubs) == 4:
                zs = [w[2] for w in hubs]
                rec["wheelbase"] = round(max(zs) - min(zs), 4)
                rec["track"] = round(sum(abs(w[0]) for w in hubs) / 2, 4)
                rec["hub_y"] = round(sum(w[1] for w in hubs) / 4, 4)
                rec["axle_mid"] = round((max(zs) + min(zs)) / 2, 4)
            else:
                problems.append(f"{len(hubs)} wheels")
            roles = {r.role for r in h.records if r.type == 1}
            rec["doors"] = len(roles & FRONT_DOOR_ROLES) + min(2, len(roles & REAR_DOOR_ROLES))
            if rec["body"] == "muscle" and rec["doors"] == 4:  # Charger SRT8 2009: a muscle saloon
                rec["body"] = "sedan"
            rec["records"] = len(h.records)
            rec["lights"] = h.counts["lights"]
            try:
                hc = cockpit.host_cockpit(payload(stream, tags["UPVH"]))
                rec["gauges"] = sorted(hc.gauge_slots)
                rec["steering_skin"] = list(hc.wheel_skin)
            except ValueError as error:
                problems.append(f"cockpit: {error}")
                rec["gauges"] = []
            rec["seat_marker"] = 10 in cockpit.seat_markers(payload(stream, tags["UPVH"]))
            # Wheel parts: what the converter fills with the Forza wheel (forza2dsf.host_wheels).
            ext_modl = payload(stream, child(child(exterior, "NONR"), "MODL"))
            if len(hubs) == 4:
                hw = forza2dsf.host_wheels(payload(stream, tags["UPVH"]), payload(stream, tags["MODL"]), ext_modl)
                rec["wheel_parts"], rec["ext_wheel_parts"] = hw.full_parts, hw.exterior_parts
                if not hw.exterior_parts:
                    problems.append("no exterior wheel part (wheel records have no LOD link)")
            rec["ext_parts"] = struct.unpack_from("<I", ext_modl)[0]
            # Size: MODL part 0 box of the clean exterior (origin + three axis vectors).
            box = struct.unpack_from("<16f", ext_modl, 0x10)
            axes = [math.dist((0, 0, 0), box[i : i + 3]) for i in (4, 8, 12)]
            rec["length"], rec["width"], rec["height"] = (round(a, 3) for a in axes)
            # Handling
            vo3d = handling.VO3D.parse(payload(stream, tags["VO3D"]))
            rec["mass"] = round(vo3d.params.get(0, 0.0), 1)
            rec["front_drive"] = round(vo3d.params.get(371, 0.0), 3)
            # Sound: a Wwise bank (SBAK; BKHD +0x0C is the bank ID), plus a granular bank on 18 cars.
            vsrt = {c.tag: c for c in tags["VSRT"].children}
            sbak = payload(stream, vsrt["SBAK"])
            rec["sound"] = {
                "vsrt_size": tags["VSRT"].size,
                "bank_id": f"{struct.unpack_from('<I', sbak, 12)[0]:08x}",
                "granular": "GRBK" in vsrt,
                "granular_md5": hashlib.md5(payload(stream, vsrt["GRBK"])).hexdigest()[:8] if "GRBK" in vsrt else None,
            }
            rec["nonr_size"] = fnonr.size
            # Materials and vertex layouts the converter writes into.
            interior_drsp = child(child(interior, "MDXN"), "DRSP")
            for label, entry in (("full", full), ("exterior", exterior)):
                drsp = child(child(entry, "MDXN"), "DRSP")
                found = dm.host_materials(stream, drsp)
                if label == "exterior":  # most exteriors keep (some of) their _LOD1 materials elsewhere
                    for other in (interior_drsp, child(child(full, "MDXN"), "DRSP")):
                        for kind, value in dm.host_materials(stream, other, lod1=True).items():
                            found.setdefault(kind, value)
                if set(found) != {dm.CHASSIS, dm.LIGHTS_MAT}:
                    problems.append(f"{label}: Chassis/Lights materials {sorted(found)}")
                strides = sorted(
                    {
                        struct.unpack_from("<I", payload(stream, child(e, "VXHD")), 12)[0]
                        for e in drsp.children
                        if e.tag == "VXCK"
                    }
                )
                rec[f"{label}_strides"] = strides
                missing = {20, 28, 32} - set(strides)
                if missing:
                    problems.append(f"{label}: no vertex buffer of stride {sorted(missing)}")
            try:
                cockpit.host_interior(stream, interior)
            except (ValueError, StopIteration, KeyError) as error:
                problems.append(f"interior: {error}")
            out.append(rec)
    return out


def _pick_model(candidates: str, stats: dict) -> str:
    """BINF candidates "A|B|C" for a truncated VSCT name -> the one matching vehicleStats."""
    options = candidates.split("|")
    if len(options) == 1:
        return options[0]
    picture = norm(stats.get("Picture1", ""))
    year = stats.get("Year", "")

    def fit(option: str) -> tuple:
        n = norm(option)
        role = next((r for r in ("cop", "taxi", "drift", "rally", "tow", "ambulance") if r in picture), "civ")
        return (year and year in option, role in n.lower(), -len(n))

    return max(options, key=fit)


# --- the Forza car ---------------------------------------------------------------------


@dataclass
class ForzaInfo:
    media: str
    game: str
    year: int | None
    make: str
    model: str  # normalised model part of the media name
    engine: Engine
    drive: str | None
    body: str
    doors: int | None
    mass: float | None
    wheelbase: float | None
    track: float | None
    length: float | None
    height: float | None
    notes: list[str] = field(default_factory=list)


_GAMEDB_ROWS: dict[tuple[str, int, int], tuple[dict[str, dict], dict[int, dict]]] = {}
_GAMEDB_CAR_COLS = (
    "Id",
    "MediaName",
    "EngineConfigID",
    "AspirationTypeId",
    "SimPeakPower",
    "DriveTypeID",
    "CurbWeight",
    "Year",
    "FamilyBodyID",
)
_GAMEDB_BODY_COLS = (
    "Id",
    "ModelWheelbase",
    "ModelFrontTrackOuter",
    "BottomCenterWheelbasePosZ",
    "PristineBoundingBoxMaxZ",
    "PristineBoundingBoxMinZ",
    "PristineBoundingBoxMaxY",
    "PristineBoundingBoxMinY",
)


def _gamedb_tables(path: Path) -> tuple[dict[str, dict], dict[int, dict]]:
    """Load the Data_Car (+ List_Cylinders) and Data_CarBody columns host_select uses, once per gamedb version."""
    st = path.stat()
    key = (str(path.resolve()), st.st_size, st.st_mtime_ns)
    hit = _GAMEDB_ROWS.get(key)
    if hit is not None:
        return hit
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        tables = {r[0].lower() for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        have_car = {r[1] for r in con.execute("PRAGMA table_info(Data_Car)")}
        car_cols = [c for c in _GAMEDB_CAR_COLS if c in have_car]
        has_cyl = "list_cylinders" in tables and "CylinderID" in have_car
        has_buckets = "data_car_buckets" in tables and "Id" in have_car
        car_keys = [*car_cols, "CylNumber", *(["CarBucket"] if has_buckets else [])]
        media_idx = car_cols.index("MediaName")
        select_exprs = [f"c.{c}" for c in car_cols]
        joins = []
        if has_cyl:
            select_exprs.append("cy.Number")
            joins.append("LEFT JOIN List_Cylinders cy ON cy.CylinderID = c.CylinderID")
        else:
            select_exprs.append("NULL")
        if has_buckets:
            select_exprs.append("cb.CarBucket")
            joins.append("LEFT JOIN Data_Car_Buckets cb ON cb.CarId = c.Id")
        cars: dict[str, dict] = {}
        for r in con.execute(f"SELECT {', '.join(select_exprs)} FROM Data_Car c {' '.join(joins)}"):
            m = r[media_idx]
            if m:
                cars.setdefault(m.lower(), dict(zip(car_keys, r)))
        bodies: dict[int, dict] = {}
        if "data_carbody" in tables:
            have_body = {r[1] for r in con.execute("PRAGMA table_info(Data_CarBody)")}
            body_cols = [c for c in _GAMEDB_BODY_COLS if c in have_body]
            if "Id" in body_cols:
                body_id_idx = body_cols.index("Id")
                body_select = ", ".join(body_cols)
                bodies = {
                    r[body_id_idx]: dict(zip(body_cols, r))
                    for r in con.execute(f"SELECT {body_select} FROM Data_CarBody")
                }
    finally:
        con.close()
    if len(_GAMEDB_ROWS) >= 8:
        _GAMEDB_ROWS.clear()
    hit = (cars, bodies)
    _GAMEDB_ROWS[key] = hit
    return hit


def _fh4_rear_doors(car, dims) -> bool:
    """Require both moving side doors and exclude split tailgates."""
    scene = getattr(car, "scene", None)
    if scene is None:
        return False
    from dsfforza.convert import fh4_doors, fh4_glass

    # door_bindings proves rigid exterior meshes and a rotating GR2 track on
    # each bone. A skeleton name alone is insufficient (research/hosts.md, #937).
    rear = fh4_doors.REAR_GLASS_ROLES
    if not rear.keys() <= scene.door_bones:
        return False
    # The Mini Traveller's two rear leaves open across the tail. Where
    # InteriorWindows retains the bind transform, its origin is the door
    # pivot (modelbin +z forward). Side doors pivot ahead of the rear axle.
    pivots = (
        -sub.origin.transform[3][2]
        for section in scene.cockpit
        for sub in section.subsections
        if isinstance(sub, fh4_glass.DoorSection) and sub.origin.bone in rear
    )
    return all(dims is not None and z < dims.mid_z + dims.wheelbase / 2 for z in pivots)


def _door_info(media, body, folder, doors_memo, *, car, dims, game, has_row):
    # Host-free hierarchy generation also calls forza_info without the PC
    # database. The loaded scene still proves doors even on an identity miss.
    if game == "FH4" and body in DOOR_RULE_BODIES and _fh4_rear_doors(car, dims):
        return 4, ["4 doors from FH4 rigid rear doors and opening clips"]
    if not has_row:
        return DEFAULT_DOORS.get(body), ["not in gamedb.slt: identity only"]
    doors = None
    if car is not None:
        doors = _carbin_doors_from_car(car, body, dims=dims)
    elif folder is not None and doors_memo is not None and body in DOOR_RULE_BODIES:
        doors = doors_memo.get(door_key(folder, media, body), lambda: _carbin_doors(folder, media, body))
    elif folder is not None:
        doors = _carbin_doors(folder, media, body)
    if doors is not None:
        return doors, [f"{doors} doors from the carbin's side glass"]
    return DEFAULT_DOORS.get(body), []


def forza_info(
    media: str,
    gamedbs: dict[str, Path] | None = None,
    game: str | None = None,
    folder: Path | None = None,
    doors_memo=None,
    *,
    car=None,
    dims=None,
) -> ForzaInfo:
    """What host selection needs about a Forza car, from gamedb.slt ({game: path}, the
    game the car is taken from first; None: out/db). `folder`: the extracted car, for a
    door-count hint from the carbin's glass sections. `doors_memo` (door_memo()): the
    door counts of earlier runs, for port_batch's plan."""
    dbs = gamedbs if isinstance(gamedbs, dict) else default_gamedbs()
    order = sorted(dbs.items(), key=lambda kv: (kv[0] != game,))
    row = body = None
    used = None
    media_l = media.lower()
    for name, path in order:
        if path is None or not Path(path).exists():
            continue
        cars, bodies = _gamedb_tables(Path(path))
        hit = cars.get(media_l)
        if hit is not None:
            row = hit
            body = bodies.get(row["Id"] * 1000)
            used = name or Path(path).name
            break
    parts = media.split("_")
    make_code = parts[0].upper()
    model = norm("".join(parts[1:-1]) if len(parts) > 2 else (parts[1] if len(parts) > 1 else ""))
    make = MAKE_NAMES.get(make_code, make_code.lower())
    if row is None:
        b = _forza_body(None, model, make_code=make_code)
        doors, notes = _door_info(media, b, folder, doors_memo, car=car, dims=dims, game=game, has_row=False)
        return ForzaInfo(
            media,
            game or "?",
            None,
            make,
            model,
            Engine(None, None, "na", None),
            None,
            b,
            doors,
            None,
            None,
            None,
            None,
            None,
            notes,
        )
    config = {1: "V", 2: "W", 3: "I", 4: "R", 5: "F", 6: "E"}.get(row.get("EngineConfigID"))
    cylinders = row.get("CylNumber")
    if config == "E":
        engine = Engine(0, "E", "electric", None)
    else:
        aspiration = {1: "na", 2: "turbo", 3: "turbo", 4: "turbo", 5: "sc", 6: "sc", 7: "turbo"}.get(
            row.get("AspirationTypeId"), "na"
        )
        if "diesel" in media.lower() or "tdi" in media.lower():
            aspiration = "diesel"
        engine = Engine(
            cylinders, config, aspiration, row["SimPeakPower"] / 10 if row.get("SimPeakPower") else None
        )  # 100 W -> kW
    drive = {1: "FWD", 2: "RWD", 3: "AWD"}.get(row.get("DriveTypeID"))
    mass = row["CurbWeight"] * 100 if row.get("CurbWeight") else None
    year = row.get("Year")
    length = height = wheelbase = track = None
    if body:
        wheelbase = body.get("ModelWheelbase")
        track = (body.get("ModelFrontTrackOuter") or 0) or None
        if body.get("PristineBoundingBoxMaxZ") is not None:
            length = body["PristineBoundingBoxMaxZ"] - body["PristineBoundingBoxMinZ"]
            height = body["PristineBoundingBoxMaxY"] - body["PristineBoundingBoxMinY"]
    fb = None if "CarBucket" in row else row.get("FamilyBodyID")
    b = _forza_body(fb, model, make_code=make_code, mass=mass, length=length, fh4_bucket=row.get("CarBucket"))
    if b in ("bus", "truck") and engine.aspiration == "turbo":  # Forza has no fuel field; trucks and buses are diesel
        engine.aspiration = "diesel"
    doors, notes = _door_info(media, b, folder, doors_memo, car=car, dims=dims, game=game or used, has_row=True)
    return ForzaInfo(
        media, str(used), year, make, model, engine, drive, b, doors, mass, wheelbase, track, length, height, notes
    )


# Door count when the carbin can't tell (None: don't score doors).
DEFAULT_DOORS = {"sedan": 4, "suv": 4, "wagon": 4, "coupe": 2, "convertible": 2, "supercar": 2, "muscle": 2, "race": 2}


def _forza_body(
    family,
    model: str,
    make_code: str = "",
    mass: float | None = None,
    length: float | None = None,
    *,
    fh4_bucket: int | None = None,
) -> str:
    """Body class from the media name, gamedb FamilyBodyID (or FH4 Data_Car_Buckets) and the
    body's size (Data_Car CurbWeight, Data_CarBody pristine bounding box)."""
    if make_code in HEAVY_MAKES or (mass and mass >= 4500) or (length and length >= 7.0):
        return "bus" if make_code == "BUS" or "bus" in model else "truck"
    if (
        model.startswith(VAN_PREFIXES)
        or any(w in model for w in VAN_WORDS)
        or model.startswith(VAN_CODES.get(make_code, ("\0",)))
    ):
        return "van"
    if (
        model.startswith(PICKUP_PREFIXES)
        or any(w in model for w in PICKUP_WORDS)
        or (make_code == "GMC" and model.startswith("sierra"))
    ):
        return "pickup"
    if any(w in model for w in SUV_WORDS) or model.startswith(SUV_CODES.get(make_code, ("\0",))):
        return "suv"
    body = FH4_CAR_BUCKETS.get(fh4_bucket) if fh4_bucket is not None else FORZA_FAMILY.get(family)
    if body is None:  # FH1 family 1 and unknown: by name. The pristine bounding box is no
        # help: its height is 2.0 m on the Focus ZX4 and 1.8 m on the Corolla.
        if any(w in model for w in WAGON_WORDS):
            return "wagon"
        return "sedan" if family is not None else "coupe"
    if body in ("sedan", "hatch") and any(w in model for w in WAGON_WORDS):
        return "wagon"
    if any(w in model for w in CONVERTIBLE_WORDS):
        return "convertible"
    american = make_code in ("CHE", "DOD", "FOR", "PON", "PLY", "OLD", "BUI", "AMC", "MRC", "SHE", "CHR")
    if american and body in ("coupe", "convertible") and any(w in model for w in MUSCLE_WORDS):
        return "muscle"
    return body


TWO_DOOR_BODIES = ("coupe", "muscle", "supercar", "convertible", "race")
DOOR_RULE_BODIES = ("sedan", "suv", "wagon", "hatch", "pickup") + TWO_DOOR_BODIES  # not vans, buses, trucks
VENT_PANE = (-0.15, 0.45)  # m: a pane ending ahead of this and shorter than this is a vent pane
FRONT_GLASS_2DOOR = 0.4  # m behind the wheelbase midpoint: the front door glass ends past it on 2-doors
FRONT_GLASS_4DOOR = 0.175  # x wheelbase: on 4-doors it ends before it (Rapide 0.167, the 3-doors from 0.185)
REAR_DOOR_START = (-0.2, 0.12)  # m from the front door glass's end: where the rear door's (or quarter's) skin starts
REAR_DOOR_END = 0.08  # m behind the rear axle: a rear door ends ahead of it, a rear quarter past it
# Vertical hidden C-pillar rear door handles (5-door hatchbacks: CIT_DS4_11, CHE_Spark_11,
# SEA_LeonCupraR_10, ALF_Giulietta_11, FH4 HON_CivicTypeR_15; research/hosts.md): compact
# non-paint, non-glass trim pieces inside the side-window vertical band, behind the rear
# door's front half and up to 0.15 m past the lower door skin's rear wheel-arch cutout.
PILLAR_HANDLE_Z = (0.04, 0.30)  # m: z extent (DS4 0.05..0.15, Spark 0.13..0.19, Leon 0.08..0.28, Civic 0.21)
PILLAR_HANDLE_Y = (0.15, 0.30)  # m: y extent above horizontal-handle cap (GTIVR6 C-pillar frit is 0.332)
PILLAR_HANDLE_AFT = (
    0.15  # m: upper C-pillar sweep behind lower door skin p[1] (matches 0.15 m handle margin; DS4 +0.115)
)
BELTLINE_HANDLE_MARGIN = (
    0.05  # m: crease-welded waist-line handles sit at/below window sill (+0.0244 m max across 105 Xbox 4-doors)
)


DOORS_MEMO = REPO / "out" / "cache" / "carbin-doors.json"


def door_key(folder: Path, media: str, body: str) -> str:
    """The door memo's key for a car's door count: the car's folder with the name, size and
    time stamp of each carbin in it (what _carbin_doors reads, forza2dsf.load_car: the
    extraction cache is shared by every worktree, and one may extract the car again), its
    media name and body class."""
    stamps = []
    with contextlib.suppress(OSError):
        for entry in os.scandir(folder):
            if entry.name.lower().endswith(".carbin"):
                st = entry.stat()
                stamps.append(f"{entry.name}:{st.st_size}:{st.st_mtime_ns}")
    stamp = hashlib.sha256("|".join(sorted(stamps)).encode("utf-8", "surrogateescape")).hexdigest()[:16]
    return f"{os.path.normcase(os.path.realpath(folder))}|{media}|{body}|{stamp}"


def door_memo():
    """The door counts port_batch's plan keeps between runs under the builder version
    (builder_version.Memo; a full roster's take minutes to measure). Call save() on it when
    done. Workers don't use it: they measure the car anyway."""
    from dsfforza.build import builder_version

    return builder_version.Memo(DOORS_MEMO)


@functools.lru_cache(maxsize=32)  # forza_info asks up to three times per car (host, sound, same vehicle)
def _carbin_doors(folder: Path, media: str, body: str | None = None) -> int | None:
    """Door count from the main carbin's left side, or None when it can't tell.

    Forza has no door sections, and the side-glass names don't say which pane is a
    door: glassLM is the rear-door window on the M5 but the door window behind a vent
    pane on the 2-door Charger Daytona, Gallardo and MP4-12C. But the `body` mesh is cut
    along the real shut lines (research/damage.md, "Doors and wings as Forza parts"), so:

    - the front door glass is the first left pane after any vent pane (short, ahead of
      the wheelbase midpoint), with panes that overlap it by more than 0.1 m;
    - a rear door is a side panel of the body that starts where that glass ends, ends
      by the rear axle, and carries a door handle (a 3-door's rear quarter, split at the
      wheel arch on the Civic Mugen and Golf GTI VR6, carries none); a rear quarter
      starts there and runs past the rear axle.

    4 doors: a rear door, and the front glass ends by 0.175 x wheelbase (saloons and SUVs
    0.06 to 0.167). 2 doors: the front glass ends past that (3-doors from 0.185: the 205
    T16's side intake carries something handle-like), or there is no rear door and the
    front glass ends 0.4 m or more behind the midpoint (2-doors 0.40 to 1.11, saloons up
    to 0.38) or a rear quarter starts behind it. Coupe, muscle, supercar, convertible and race bodies never get 4 (side
    intakes ahead of a mid-engine's rear wheel look like rear doors). A rear-door pane that
    touches the front one is still a rear door (2004 WRX STi, S204, Carlton, Rapide)."""
    if body not in DOOR_RULE_BODIES:
        return None  # vans, buses, trucks: their glass and doors don't follow a car's
    folder_p = Path(folder)
    path_key = (str(folder_p), media, body)
    if path_key in _CARBIN_DOORS_BY_PATH:
        return _CARBIN_DOORS_BY_PATH[path_key]
    try:
        from dsfforza.convert import forza2dsf

        fast = _carbin_doors_fast(folder_p, media, body)
        if fast is not _DOOR_CACHE_MISS:
            if len(_CARBIN_DOORS_BY_PATH) >= 32:
                _CARBIN_DOORS_BY_PATH.clear()
            _CARBIN_DOORS_BY_PATH[path_key] = fast
            return fast
        car = forza2dsf.load_car(folder_p, media)
    except (OSError, ValueError):
        return None
    return _carbin_doors_from_car(car, body)


def _carbin_doors_fast(folder: Path, media: str, body: str | None):
    """Fast path for `_carbin_doors` when the cached gamedb already has `(wheelbase, mid_z)`:
    parses only the main carbin (no `vanilla_sections`, wheel carbin, or rotor carbins)."""
    from dsfforza.convert import forza2dsf
    from dsfforza.formats import carbin

    db = forza2dsf.cached_gamedb(folder)
    if db is None or not db.exists():
        return _DOOR_CACHE_MISS
    cars, bodies = _gamedb_tables(db)
    row = cars.get(media.lower())
    body_row = bodies.get(row["Id"] * 1000) if row is not None else None
    wb = body_row.get("ModelWheelbase") if body_row is not None else None
    mid_z = body_row.get("BottomCenterWheelbasePosZ") if body_row is not None else None
    if not wb or mid_z is None:
        return _DOOR_CACHE_MISS
    path = forza2dsf.find_file(folder, f"{media}.carbin")
    if path is None:
        return None
    sections = carbin.parse(path.read_bytes())
    return _carbin_doors_from_sections(sections, float(wb), float(mid_z), body)


_CARBIN_DOORS_CACHE: dict[tuple[int, str | None], tuple[object, int | None]] = {}
_CARBIN_DOORS_BY_PATH: dict[tuple[str, str, str | None], int | None] = {}
_DOOR_CACHE_MISS = object()


def _doors_cache_get(car, body: str | None):
    hit = _CARBIN_DOORS_CACHE.get((id(car), body))
    if hit is not None and hit[0]() is car:
        return hit[1]
    folder, name = getattr(car, "folder", None), getattr(car, "name", None)
    if folder is not None and name is not None:
        return _CARBIN_DOORS_BY_PATH.get((str(Path(folder)), name, body), _DOOR_CACHE_MISS)
    return _DOOR_CACHE_MISS


def _doors_cache_put(car, body: str | None, result: int | None) -> None:
    import weakref
    from contextlib import suppress

    if len(_CARBIN_DOORS_CACHE) >= 16:
        _CARBIN_DOORS_CACHE.clear()
    with suppress(TypeError):
        _CARBIN_DOORS_CACHE[(id(car), body)] = (weakref.ref(car), result)
    folder, name = getattr(car, "folder", None), getattr(car, "name", None)
    if folder is not None and name is not None:
        if len(_CARBIN_DOORS_BY_PATH) >= 32:
            _CARBIN_DOORS_BY_PATH.clear()
        _CARBIN_DOORS_BY_PATH[(str(Path(folder)), name, body)] = result


def _carbin_doors_from_sections(sections, wheelbase: float, mid_z: float, body: str | None) -> int | None:
    from dsfforza.convert.forza_materials import glass_name
    from dsfforza.formats.carbin import pool_arrays, sub_tri_array

    sign = 0.0
    panes_zy = []
    for s in sections:
        if not _RE_GLASS_LEFT.fullmatch(glass_name(s.name)):  # lexanLF..: race cars' (#439)
            continue
        subs = [sub for sub in s.subsections if sub.lod > 0]
        if not subs:
            continue
        lod = min(sub.lod for sub in subs)
        z_lo = y_lo = float("inf")
        z_hi = y_hi = float("-inf")
        any_pts = False
        for sub in subs:
            if sub.lod != lod:
                continue
            t_arr = sub_tri_array(sub)
            if not len(t_arr):
                continue
            pts = pool_arrays(s.vertices_for(sub))[0][t_arr.ravel()]
            any_pts = True
            z_lo = min(z_lo, float(pts[:, 2].min()))
            z_hi = max(z_hi, float(pts[:, 2].max()))
            y_lo = min(y_lo, float(pts[:, 1].min()))
            y_hi = max(y_hi, float(pts[:, 1].max()))
            sign += float(pts[:, 0].sum())
        if any_pts:
            # Forza's front is -z; measure backwards from the wheelbase midpoint.
            panes_zy.append((z_lo - mid_z, z_hi - mid_z, y_lo, y_hi))
    if not panes_zy:
        return None
    panes_zy.sort()
    i = 0
    while i + 1 < len(panes_zy) and panes_zy[i][1] < VENT_PANE[0] and panes_zy[i][1] - panes_zy[i][0] < VENT_PANE[1]:
        i += 1
    glass_y = (min(p[2] for p in panes_zy[i:]), max(p[3] for p in panes_zy[i:]))
    panes = [(p[0], p[1]) for p in panes_zy]
    panels, handles, pillar_handles = _side_parts_sections(sections, mid_z, 1.0 if sign >= 0 else -1.0, glass_y=glass_y)
    return door_count(panes, panels, handles, wheelbase, body, pillar_handles=pillar_handles, glass_y=glass_y)


def _carbin_doors_from_car(car, body: str | None = None, *, dims=None) -> int | None:
    """_carbin_doors using an already-loaded ForzaCar (avoids re-parsing the carbin)."""
    if body not in DOOR_RULE_BODIES:
        return None
    cached = _doors_cache_get(car, body)
    if cached is not _DOOR_CACHE_MISS:
        return cached
    if dims is None:
        try:
            from dsfforza.convert import forza2dsf

            dims = forza2dsf.car_dims(car, fit_arches=False)
        except (OSError, ValueError):
            return None
    result = _carbin_doors_from_sections(car.sections, dims.wheelbase, dims.mid_z, body)
    _doors_cache_put(car, body, result)
    return result


def _rear_panel_has_handle(
    panel: tuple[float, float, float, float],
    handles: list,
    pillar_handles: list,
    glass_y: tuple[float, float] | None,
    rear_axle: float,
) -> bool:
    if any(panel[0] + 0.25 <= hz <= panel[1] and panel[2] <= hy <= panel[3] + 0.15 for hz, hy in handles):
        return True
    if not pillar_handles or glass_y is None:
        return False
    z_hi = min(panel[1] + PILLAR_HANDLE_AFT, rear_axle + REAR_DOOR_END)
    return any(panel[0] + 0.25 <= hz <= z_hi and glass_y[0] <= hy <= glass_y[1] for hz, hy in pillar_handles)


def door_count(
    panes: list,
    panels: list,
    handles: list,
    wheelbase: float,
    body: str | None,
    *,
    pillar_handles: list = (),
    glass_y: tuple[float, float] | None = None,
) -> int | None:
    """_carbin_doors' rule on measured parts (z in m from the wheelbase midpoint
    backwards): left side panes (z0, z1), body panels (z0, z1, y0, y1), door handle
    centres (z, y), optional vertical C-pillar trim handle centres (z, y) and side-glass
    vertical band (y0, y1)."""
    panes = sorted(panes)
    i = 0
    while i + 1 < len(panes) and panes[i][1] < VENT_PANE[0] and panes[i][1] - panes[i][0] < VENT_PANE[1]:
        i += 1
    start, end = panes[i]
    for z0, z1 in panes[i + 1 :]:
        if z0 < end - 0.1:
            end = max(end, z1)
    if end - start > 1.6:
        return None  # one pane for every side window (Prius)
    rear_axle = wheelbase / 2
    near = [p for p in panels if end + REAR_DOOR_START[0] <= p[0] <= end + REAR_DOOR_START[1] and p[1] - p[0] >= 0.5]
    rear = [
        p
        for p in near
        if p[1] <= rear_axle + REAR_DOOR_END and _rear_panel_has_handle(p, handles, pillar_handles, glass_y, rear_axle)
    ]
    quarter = [p for p in near if p[1] > rear_axle + REAR_DOOR_END]
    long_front = end > FRONT_GLASS_4DOOR * wheelbase
    if rear and not long_front:
        return None if body in TWO_DOOR_BODIES else 4
    if long_front or end >= FRONT_GLASS_2DOOR or quarter:
        return 2
    return None


def _vertex_roots(v0: list[int], v1: list[int], v2: list[int], n_verts: int) -> list[int]:
    """Union-Find over vertex indices joined by triangle triples `(v0, v1, v2)`."""
    parent = list(range(n_verts))
    for a, b, c in zip(v0, v1, v2):
        ra = a
        while parent[ra] != ra:
            parent[ra] = parent[parent[ra]]
            ra = parent[ra]
        rb = b
        while parent[rb] != rb:
            parent[rb] = parent[parent[rb]]
            rb = parent[rb]
        if ra != rb:
            parent[rb] = ra
        rc = c
        while parent[rc] != rc:
            parent[rc] = parent[parent[rc]]
            rc = parent[rc]
        if ra != rc:
            parent[rc] = ra
    for v in range(n_verts):
        r = v
        while parent[r] != r:
            r = parent[r]
        parent[v] = r
    return parent


def _side_parts_collect(body, lod: int):
    import numpy as np

    from dsfforza.convert import forza_materials as fm
    from dsfforza.formats.carbin import pool_arrays, sub_tri_array

    pool_offsets: dict[int, int] = {}
    pos_chunks: list[np.ndarray] = []
    tri_chunks: list[np.ndarray] = []
    paint_chunks: list[np.ndarray] = []
    non_handle_chunks: list[np.ndarray] = []
    mat_chunks: list[np.ndarray] = []
    mat_to_id: dict[str, int] = {}
    n_verts = 0
    for sub in body.subsections:
        if sub.lod != lod:
            continue
        t_arr = sub_tri_array(sub)
        if not len(t_arr):
            continue
        pool = body.vertices_for(sub)
        pid = id(pool)
        base = pool_offsets.get(pid)
        if base is None:
            pos = pool_arrays(pool)[0]
            base = n_verts
            pool_offsets[pid] = base
            pos_chunks.append(pos)
            n_verts += len(pos)
        tri_chunks.append(t_arr.astype(np.int32, copy=False) + base)
        mname = sub.material or ""
        role = fm.classify(mname)[0]
        paint_chunks.append(np.full(len(t_arr), role == fm.PAINT, dtype=bool))
        # Paint skins, window glass, and breakable window frit are not C-pillar or bar handles.
        is_non_handle = role in (fm.PAINT, fm.GLASS) or mname == "black_glass_breakable"
        non_handle_chunks.append(np.full(len(t_arr), is_non_handle, dtype=bool))
        mid = mat_to_id.setdefault(mname, len(mat_to_id))
        mat_chunks.append(np.full(len(t_arr), mid, dtype=np.int32))
    if not tri_chunks:
        return None
    return (
        np.concatenate(pos_chunks, axis=0).astype(np.float64, copy=False),
        np.concatenate(tri_chunks, axis=0),
        np.concatenate(paint_chunks, axis=0),
        np.concatenate(non_handle_chunks, axis=0),
        np.concatenate(mat_chunks, axis=0),
        n_verts,
    )


def _side_parts_paint_areas(all_pos, all_tri_v, all_paint, tri_comp, n_comps: int, sign: float) -> tuple:
    import numpy as np

    paint_tris = all_tri_v[all_paint]
    if not len(paint_tris):
        z = np.zeros(n_comps, dtype=np.float64)
        return z, z
    p0 = all_pos[paint_tris[:, 0]]
    a = all_pos[paint_tris[:, 1]] - p0
    b = all_pos[paint_tris[:, 2]] - p0
    nx = a[:, 1] * b[:, 2] - a[:, 2] * b[:, 1]
    ny = a[:, 2] * b[:, 0] - a[:, 0] * b[:, 2]
    nz = a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]
    area = np.sqrt((nx * nx + ny * ny) + nz * nz) * 0.5
    is_side = (area > 0.0) & ((nx * sign) / np.where(area > 0.0, 2.0 * area, 1.0) > 0.5)
    p_comp = tri_comp[all_paint]
    return (
        np.bincount(p_comp, weights=area, minlength=n_comps),
        np.bincount(p_comp, weights=np.where(is_side, area, 0.0), minlength=n_comps),
    )


def _welded_side_handles(
    all_pos,
    all_tri_v,
    all_non_handle,
    all_mat,
    tri_comp,
    comp_counts,
    mid_z: float,
    sign: float,
    glass_y: tuple[float, float] | None,
) -> list[tuple[float, float]]:
    """Reassemble sharp-edged bar handles (e.g. 1966 chrome handles on FOR_CountrySquire_66)
    whose faces are split into < 12-triangle pieces by hard-edge vertex-normal duplication,
    welding exact coincident vertex positions within the same material."""
    import numpy as np

    signed_x = all_pos[:, 0] * sign
    tri_min_x = np.minimum(
        np.minimum(signed_x[all_tri_v[:, 0]], signed_x[all_tri_v[:, 1]]),
        signed_x[all_tri_v[:, 2]],
    )
    mask = (~all_non_handle) & (comp_counts[tri_comp] < 12) & (tri_min_x >= 0.5)
    if not np.any(mask):
        return []
    stv = all_tri_v[mask]
    flat_v = stv.ravel()
    flat_m = np.repeat(all_mat[mask], 3)
    wpos = all_pos[flat_v] + 0.0  # normalize -0.0 -> +0.0 for exact coordinate equality
    key_dt = np.dtype([("x", "<f8"), ("y", "<f8"), ("z", "<f8"), ("m", "<i4")])
    keys = np.empty(len(flat_v), dtype=key_dt)
    keys["x"] = wpos[:, 0]
    keys["y"] = wpos[:, 1]
    keys["z"] = wpos[:, 2]
    keys["m"] = flat_m
    _, inv = np.unique(keys, return_inverse=True)
    n_q = int(inv.max()) + 1
    wtri = inv.reshape(-1, 3)
    wroots = np.asarray(
        _vertex_roots(wtri[:, 0].tolist(), wtri[:, 1].tolist(), wtri[:, 2].tolist(), n_q),
        dtype=np.int32,
    )
    wt_roots = wroots[wtri[:, 0]]
    wu, wf = np.unique(wt_roots, return_index=True)
    wo = wu[np.argsort(wf)]
    nw = len(wo)
    wr2c = np.full(n_q, -1, dtype=np.int32)
    wr2c[wo] = np.arange(nw, dtype=np.int32)
    wt_comp = wr2c[wt_roots]
    wcounts = np.bincount(wt_comp, minlength=nw)
    wf_comp = np.repeat(wt_comp, 3)
    wminz, wmaxz = np.full(nw, np.inf), np.full(nw, -np.inf)
    wminy, wmaxy = np.full(nw, np.inf), np.full(nw, -np.inf)
    np.minimum.at(wminz, wf_comp, wpos[:, 2] - mid_z)
    np.maximum.at(wmaxz, wf_comp, wpos[:, 2] - mid_z)
    np.minimum.at(wminy, wf_comp, wpos[:, 1])
    np.maximum.at(wmaxy, wf_comp, wpos[:, 1])
    y_cap = glass_y[0] + BELTLINE_HANDLE_MARGIN if glass_y is not None else float("inf")
    out = []
    for c in range(nw):
        z0, z1 = float(wminz[c]), float(wmaxz[c])
        y0, y1 = float(wminy[c]), float(wmaxy[c])
        hy = (y0 + y1) / 2
        if wcounts[c] >= 12 and 0.08 <= z1 - z0 <= 0.4 and y1 - y0 <= 0.15 and hy <= y_cap:
            out.append(((z0 + z1) / 2, hy))
    return out


def _side_parts_sections(
    sections, mid_z: float, sign: float, *, glass_y: tuple[float, float] | None = None
) -> tuple[list, list, list]:
    """The `body` section's pieces on the carbin's left side (finest LOD past 0), as
    triangles joined through shared vertices (damage.part_components): panels, side-facing
    paint skins of at least 0.12 m2, as (z0, z1, y0, y1); horizontal door handles, small
    pieces (0.08 to 0.4 m long, at most 0.15 m tall, 12 triangles or more, plus same-material
    crease-welded bar handles at/below the beltline) at the side, as their centre (z, y); and
    vertical C-pillar trim handles (non-paint, non-glass, 0.04 to 0.30 m long, 0.15 to 0.30 m
    tall, 12 triangles or more) as (z, y). z from the wheelbase midpoint backwards."""
    import numpy as np

    body = next((s for s in sections if s.name == "body"), None)
    lods = [sub.lod for sub in body.subsections if sub.lod > 0] if body is not None else []
    if not lods:
        return [], [], []
    collected = _side_parts_collect(body, min(lods))
    if collected is None:
        return [], [], []
    all_pos, all_tri_v, all_paint, all_non_handle, all_mat, n_verts = collected

    roots = np.asarray(
        _vertex_roots(all_tri_v[:, 0].tolist(), all_tri_v[:, 1].tolist(), all_tri_v[:, 2].tolist(), n_verts),
        dtype=np.int32,
    )
    tri_roots = roots[all_tri_v[:, 0]]
    uniq_roots, first_idx = np.unique(tri_roots, return_index=True)
    ordered_roots = uniq_roots[np.argsort(first_idx)]
    n_comps = len(ordered_roots)
    root_to_cid = np.full(n_verts, -1, dtype=np.int32)
    root_to_cid[ordered_roots] = np.arange(n_comps, dtype=np.int32)
    tri_comp = root_to_cid[tri_roots]
    comp_counts = np.bincount(tri_comp, minlength=n_comps)

    used_verts = np.unique(all_tri_v)
    v_comp = root_to_cid[roots[used_verts]]
    pts = all_pos[used_verts]
    min_xs = np.full(n_comps, np.inf)
    min_zs, max_zs = np.full(n_comps, np.inf), np.full(n_comps, -np.inf)
    min_ys, max_ys = np.full(n_comps, np.inf), np.full(n_comps, -np.inf)
    np.minimum.at(min_xs, v_comp, pts[:, 0] * sign)
    zs, ys = pts[:, 2] - mid_z, pts[:, 1]
    np.minimum.at(min_zs, v_comp, zs)
    np.maximum.at(max_zs, v_comp, zs)
    np.minimum.at(min_ys, v_comp, ys)
    np.maximum.at(max_ys, v_comp, ys)
    comp_total, comp_side = _side_parts_paint_areas(all_pos, all_tri_v, all_paint, tri_comp, n_comps, sign)
    comp_non_handle = np.zeros(n_comps, dtype=bool)
    np.logical_or.at(comp_non_handle, tri_comp, all_non_handle)

    panels, handles, pillar_handles = [], [], []
    for c in range(n_comps):
        z0, z1 = float(min_zs[c]), float(max_zs[c])
        y0, y1 = float(min_ys[c]), float(max_ys[c])
        sz, sy = z1 - z0, y1 - y0
        if min_xs[c] >= 0.5 and comp_counts[c] >= 12 and 0.08 <= sz <= 0.4 and sy <= 0.15:
            handles.append(((z0 + z1) / 2, (y0 + y1) / 2))
            continue
        if comp_side[c] >= 0.12 and comp_side[c] >= 0.5 * comp_total[c]:
            panels.append((z0, z1, y0, y1))
            continue
        if (
            min_xs[c] >= 0.5
            and comp_counts[c] >= 12
            and not comp_non_handle[c]
            and PILLAR_HANDLE_Z[0] <= sz <= PILLAR_HANDLE_Z[1]
            and PILLAR_HANDLE_Y[0] < sy <= PILLAR_HANDLE_Y[1]
        ):
            pillar_handles.append(((z0 + z1) / 2, (y0 + y1) / 2))
    handles.extend(
        _welded_side_handles(all_pos, all_tri_v, all_non_handle, all_mat, tri_comp, comp_counts, mid_z, sign, glass_y)
    )
    return sorted(panels), handles, pillar_handles


# --- scoring ------------------------------------------------------------------------


@functools.lru_cache(maxsize=512)
def _model_parts_cached(pic_raw: str, year_raw, model_raw: str) -> tuple[str, str, int | None, str]:
    pic = _RE_UNLICENSED.sub("", pic_raw.lower())
    pic = _RE_PIC_SUFFIX.sub("", pic)
    make = ""
    for name in _SORTED_MAKE_NAMES:
        if pic.startswith(name + "_"):
            make, pic = MAKE_ALIASES.get(name, name), pic[len(name) + 1 :]
            break
    year = _float(year_raw)
    if year is None:
        m = _RE_YEAR4.search(model_raw)
        year = float(m.group(0)) if m else None
    family = _alias(norm(pic.split("_")[0])) if make else ""
    return make, norm(pic), int(year) if year else None, family


def _model_parts(host: dict) -> tuple[str, str, int | None, str]:
    """(make, normalised model, year, model family) of a vanilla host, from vehicleStats
    Picture1 ("ford_mustang_shelby_gt500_old": ford, mustangshelbygt500, 1967, mustang)."""
    stats = host["stats"]
    return _model_parts_cached(stats.get("Picture1", ""), stats.get("Year"), host["model"])


def _alias(model: str) -> str:
    return MODEL_ALIASES.get(model, model)


def identity_score(host: dict, car: ForzaInfo) -> tuple[float, str | None]:
    make, model, year, family = _model_parts(host)
    car_make = MAKE_ALIASES.get(car.make, car.make)
    if not make or make != car_make:
        return 0.0, None
    a, b = _alias(model), _alias(car.model)
    close_year = year is None or car.year is None or abs(year - car.year) <= 4
    if a and b and (a in (b, car.model) or model == b) and close_year:
        return 60.0, f"same model ({host['model']})"
    # Families are words of 3+ letters (skyline, mustang) or short names with a digit (a4, q7, r8).
    if (len(family) >= 3 or (len(family) == 2 and any(c.isdigit() for c in family))) and (
        b.startswith(family) or car.model.startswith(family)
    ):
        return 30.0, f"same model family ({host['model']})"
    if a and b and (a in b or b in a) and min(len(a), len(b)) >= 3:
        return 30.0, f"same model family ({host['model']})"
    return 6.0, "same make"


# Corporate groups (make names as in MAKE_NAMES / vehicleStats pictures): their
# badge-engineered twins share one body and cabin (Chevrolet Express / GMC Savana,
# Silverado / Sierra, Tahoe / Yukon, Ford / Mercury).
MAKE_GROUPS = {
    "gm": (
        "chevrolet",
        "gmc",
        "pontiac",
        "buick",
        "cadillac",
        "oldsmobile",
        "hummer",
        "holden",
        "vauxhall",
        "opel",
        "saturn",
    ),
    "chrysler": ("dodge", "chrysler", "plymouth", "jeep"),
    "ford": ("ford", "mercury", "lincoln", "shelby"),
    "vw": ("volkswagen", "audi", "seat", "skoda"),
    "toyota": ("toyota", "lexus", "scion"),
    "nissan": ("nissan", "infiniti"),
    "honda": ("honda", "acura"),
}
# A host is the same vehicle as the Forza car (same model, or a badge twin) only
# with the same body class, model years this close and these dimensions.
SAME_VEHICLE_YEARS = 4
SAME_VEHICLE_WHEELBASE = 0.025  # relative
SAME_VEHICLE_LENGTH = 0.04  # relative
TWIN_WHEELBASE = 0.01  # relative, badge twins (two makes)
TWIN_LENGTH = 0.01


def make_group(make: str) -> str:
    make = MAKE_ALIASES.get(make, make)
    return next((g for g, makes in MAKE_GROUPS.items() if make in makes), make)


def same_vehicle(host: dict, car: ForzaInfo) -> str | None:
    """Why the vanilla host is the same vehicle as the Forza car, or None: the same
    model (identity_score's "same model": make, model name, year within 4) or a
    badge-engineered twin (another make of the same group), either way with the
    same body class, model years within SAME_VEHICLE_YEARS and wheelbase and length
    within SAME_VEHICLE_WHEELBASE / SAME_VEHICLE_LENGTH. A host that only shares a
    model family (A4 Avant 2004 on the A4 2010) or a platform (Yukon XL 2001 on the
    Escalade 2007) is not the same vehicle: its cabin differs."""
    make, _, year, _ = _model_parts(host)
    if not make or year is None or car.year is None or abs(year - car.year) > SAME_VEHICLE_YEARS:
        return None
    if host["body"] != car.body:
        return None
    if not (car.wheelbase and host.get("wheelbase")):
        return None
    wb = abs(car.wheelbase - host["wheelbase"]) / host["wheelbase"]
    if wb > SAME_VEHICLE_WHEELBASE:
        return None
    if car.length and host.get("length") and abs(car.length - host["length"]) / host["length"] > SAME_VEHICLE_LENGTH:
        return None
    size = f"{host['body']}, {year} vs {car.year}, wheelbase {host['wheelbase']:.3f} vs {car.wheelbase:.3f} m"
    ident, text = identity_score(host, car)
    if ident >= 60:
        return f"{text}; {size}"
    # Badge engineering: one vehicle sold under two makes of a group. Platform mates
    # (300C / Charger, Cuda / Challenger, Golf / Scirocco) share a wheelbase but not
    # the cabin; their lengths differ by 1.6% and more, or they carry the same badge.
    raw = make_parts_raw(host)
    if raw == car.make or make_group(raw) != make_group(car.make) or make_group(raw) not in MAKE_GROUPS:
        return None
    if (
        wb > TWIN_WHEELBASE
        or not (car.length and host.get("length"))
        or (abs(car.length - host["length"]) / host["length"] > TWIN_LENGTH)
    ):
        return None
    return (
        f"badge twin ({host['model']}, {make_group(raw).upper()} group); {size}, length "
        f"{host['length']:.3f} vs {car.length:.3f} m"
    )


def same_vehicle_for(
    media: str,
    host_id: int,
    dsf: Path | None = None,
    game: str | None = None,
    folder: Path | None = None,
    gamedbs: dict[str, Path] | None = None,
    lua: Path | None = DEFAULT_LUA,
    *,
    car=None,
) -> str | None:
    """same_vehicle for a Forza car on a vanilla host given by spool ID."""
    host = next((h for h in survey(dsf, lua) if h["id"] == host_id), None)
    return same_vehicle(host, forza_info(media, gamedbs, game, folder, car=car)) if host else None


@functools.lru_cache(maxsize=512)
def _make_parts_raw_cached(pic_raw: str) -> str:
    pic = _RE_UNLICENSED.sub("", pic_raw.lower())
    for name in _SORTED_MAKE_NAMES:
        if pic.startswith(name + "_"):
            return name
    return ""


def make_parts_raw(host: dict) -> str:
    """The host's make as its vehicleStats picture names it, before MAKE_ALIASES."""
    return _make_parts_raw_cached(host["stats"].get("Picture1", ""))


def score_host(host: dict, car: ForzaInfo, mode: str = "host") -> tuple[float, list[str]]:
    """(score, reasons). mode "sound" ranks by engine alone (identity, engine, era)."""
    why: list[str] = []
    total = 0.0
    ident, text = identity_score(host, car)
    total += ident
    if text:
        why.append(f"+{ident:.0f} {text}")
    engine = dsf_engine(host["stats"])
    pts, reasons = engine_score(engine, car.engine)
    total += pts
    why.append(f"+{pts:.0f} engine {engine.text()}" + (f" ({', '.join(reasons)})" if reasons else ""))
    year = _float(host["stats"].get("Year"))
    if year and car.year:
        pts = 5 * max(0.0, 1 - abs(year - car.year) / 30)
        total += pts
        if pts >= 2.5:
            why.append(f"+{pts:.0f} era {year:.0f}")
    if mode == "sound":
        return total, why
    sim = body_similarity(host["body"], car.body)
    pts = 15 * sim
    total += pts
    if pts:
        why.append(f"+{pts:.0f} body {host['body']}" + ("" if sim == 1 else f" (car {car.body})"))
    if car.doors and host.get("doors") and car.doors == host["doors"]:
        total += 6
        why.append(f"+6 {host['doors']} doors")
    host_drive = {"4WD": "AWD"}.get(host["stats"].get("Drivetrain"), host["stats"].get("Drivetrain"))
    if car.drive and host_drive == car.drive:
        total += 4
        why.append(f"+4 {car.drive}")
    size = 0.0
    if car.wheelbase and host.get("wheelbase"):
        size += 6 * max(0.0, 1 - abs(car.wheelbase - host["wheelbase"]) / 0.6)
    if car.track and host.get("track"):
        size += 3 * max(0.0, 1 - abs(car.track - host["track"] - 0.22) / 0.35)  # outer track vs hub track
    if car.length and host.get("length"):
        size += 3 * max(0.0, 1 - abs(car.length - host["length"]) / 1.2)
    if car.height and host.get("height"):
        size += 3 * max(0.0, 1 - abs(car.height - host["height"]) / 0.5)
    if car.mass:
        mass = host.get("mass") or 1700.0  # VO3D default when p0 is not set (2 vanilla cars)
        size += 4 * max(0.0, 1 - abs(math.log(car.mass / mass)) / math.log(1.6))
    total += size
    why.append(f"+{size:.0f} size (wheelbase {host.get('wheelbase', 0):.2f}, {host.get('mass', 0):.0f} kg)")
    if not {1, 2} <= set(host.get("gauges", [])):
        total -= 3
        why.append("-3 not both gauges (speed 2, tach 1)")
    if _RE_DRIFT_RALLY.search(host["model"]):  # the civilian sibling is a better base
        total -= 8
        why.append("-8 drift/rally variant of a vanilla car")
    if host["category"] in HEAVY_CATEGORIES and car.body not in ("bus", "truck", "van"):
        total -= 20
        why.append("-20 heavy vehicle")
    return total, why


@dataclass
class Ranked:
    id: int
    score: float
    host: dict
    reasons: list[str]
    excluded: str | None = None


def rank(car: ForzaInfo, hosts: list[dict], allow_special: bool = False, mode: str = "host") -> list[Ranked]:
    """Every vanilla host, best first; excluded hosts (special categories, converter
    problems) at the end with the reason."""
    out = []
    for h in hosts:
        score, reasons = score_host(h, car, mode)
        excluded = None
        if h["problems"] and mode == "host":
            excluded = "; ".join(h["problems"])
        elif h["category"] in SPECIAL_CATEGORIES and not allow_special:
            excluded = f"special vehicle ({h['category_name']})"
        out.append(Ranked(h["id"], round(score, 2), h, reasons, excluded))
    out.sort(key=lambda r: (r.excluded is not None, -r.score, r.id))
    return out


def choose(
    media: str,
    dsf: Path | None = None,
    game: str | None = None,
    folder: Path | None = None,
    gamedbs: dict[str, Path] | None = None,
    lua: Path | None = DEFAULT_LUA,
    allow_special: bool = False,
    mode: str = "host",
    *,
    car=None,
) -> tuple[int, list[Ranked], ForzaInfo]:
    """The best host for one Forza car: (spool ID, ranking, car info)."""
    hosts = survey(dsf, lua)
    info = forza_info(media, gamedbs, game, folder, car=car)
    ranking = rank(info, hosts, allow_special, mode)
    if ranking[0].excluded:
        raise SystemExit(f"{media}: no usable host")
    return ranking[0].id, ranking, info


def describe(car: ForzaInfo) -> str:
    return (
        f"{car.media} ({car.game}): {car.year} {car.make} {car.model}, {car.engine.text()}, {car.drive}, "
        f"{car.body}, {car.doors or '?'} doors, {car.mass or 0:.0f} kg, wheelbase {car.wheelbase or 0:.2f}"
    )


def host_line(r: Ranked) -> str:
    h = r.host
    return f"{r.id:4} {r.score:6.1f}  {h['class'][:17]:17} {h['model'][:30]:30} " + (
        "EXCLUDED: " + r.excluded if r.excluded else "; ".join(r.reasons)
    )


# --- whole roster -----------------------------------------------------------------------

ROSTER_COLUMNS = [
    "media",
    "game",
    "year",
    "body",
    "doors",
    "engine",
    "drive",
    "mass",
    "host",
    "host_model",
    "host_class",
    "host_body",
    "score",
    "next",
    "margin",
    "flags",
    "reasons",
]


def roster_flags(car: ForzaInfo, best: Ranked, runner: Ranked | None) -> list[str]:
    """Reasons to look at a pick by hand."""
    flags = []
    host = best.host
    sim = body_similarity(host["body"], car.body)
    if sim < 0.5:
        flags.append(f"body {car.body} on {host['body']}")
    if car.doors and host.get("doors") and car.doors != host["doors"] and sim < 1:
        flags.append(f"{car.doors} doors on {host['doors']}")
    if best.score < 45:
        flags.append("low score")
    if (
        car.engine.cylinders
        and dsf_engine(host["stats"]).cylinders
        and abs(car.engine.cylinders - dsf_engine(host["stats"]).cylinders) > 2
    ):
        flags.append(f"{car.engine.cylinders} cyl on {dsf_engine(host['stats']).cylinders}")
    if car.wheelbase and host.get("wheelbase") and abs(car.wheelbase - host["wheelbase"]) > 0.6:
        flags.append(f"wheelbase {car.wheelbase:.2f} on {host['wheelbase']:.2f}")
    if runner is not None and best.score - runner.score < 1 and (body_similarity(runner.host["body"], car.body) > sim):
        flags.append(f"close call with {runner.id} ({runner.host['body']})")
    if car.notes and car.notes[0].startswith("not in gamedb"):
        flags.append("no gamedb row")
    return flags


def roster_table(hosts: list[dict], roster: Path, cache: Path, out: Path | None) -> list[dict]:
    """host_select over every car in the Forza roster (FH1 first, as port_car picks), one row
    per car with the pick, the runner-up, and flags for picks that look wrong."""
    import csv

    rows = []
    with roster.open(encoding="utf-8") as f:
        cars = [r for r in csv.DictReader(f, delimiter="\t") if r["kind"] == "car"]
    for r in cars:
        games = r["games"].split(",")
        game = "FH1" if "FH1" in games else games[0]
        folder = cache / game.lower() / r["media_name"]
        car = forza_info(r["media_name"], None, game, folder if folder.exists() else None)
        ranking = [x for x in rank(car, hosts) if not x.excluded]
        best, runner = ranking[0], (ranking[1] if len(ranking) > 1 else None)
        flags = roster_flags(car, best, runner)
        rows.append(
            {
                "media": car.media,
                "game": game,
                "year": car.year or "",
                "body": car.body,
                "doors": car.doors or "",
                "engine": car.engine.text(),
                "drive": car.drive or "",
                "mass": round(car.mass or 0),
                "host": best.id,
                "host_model": best.host["model"],
                "host_class": best.host["class"],
                "host_body": best.host["body"],
                "score": best.score,
                "next": f"{runner.id} {runner.host['model']}" if runner else "",
                "margin": round(best.score - runner.score, 1) if runner else "",
                "flags": "; ".join(flags),
                "reasons": "; ".join(best.reasons),
            }
        )
    lines = ["\t".join(ROSTER_COLUMNS)] + ["\t".join(str(row[c]) for c in ROSTER_COLUMNS) for row in rows]
    text = "\n".join(lines) + "\n"
    if out:
        out.write_text(text, encoding="utf-8")
        print(f"wrote {out}: {len(rows)} cars, {sum(bool(r['flags']) for r in rows)} flagged")
    else:
        sys.stdout.write(text)
    return rows


# --- CLI ------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0], formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--dsf", type=Path, default=None, help="vanilla dngvehicles.sp (default: from $DSF_GAME_DIR)")
    parser.add_argument("--lua", type=Path, default=DEFAULT_LUA, help="decompiled vehiclestats.lua")
    parser.add_argument("--refresh", action="store_true", help="re-read the archive instead of the cache")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("rank", help="rank vanilla hosts for Forza cars")
    p.add_argument("cars", nargs="+", metavar="NAME[@fh1|@fm4]")
    p.add_argument("--top", type=int, default=8)
    p.add_argument("--allow-special", action="store_true", help="consider cop/taxi/emergency/... entries")
    p.add_argument("--sound", action="store_true", help="rank by engine only (for --sound-host)")
    p.add_argument("--cache", type=Path, default=REPO / "out" / "cache", help="port_car extraction cache")
    p = sub.add_parser("roster", help="pick a host for every car in research/forza-roster.tsv and flag odd picks")
    p.add_argument("--roster", type=Path, default=REPO / "research" / "forza-roster.tsv")
    p.add_argument("--tsv", type=Path, help="write the table here (default: stdout)")
    p.add_argument("--cache", type=Path, default=REPO / "out" / "cache", help="port_car extraction cache")
    p = sub.add_parser("survey", help="print (or write) the vanilla fleet as hosts")
    p.add_argument("--tsv", type=Path)
    args = parser.parse_args(argv)
    args.dsf = game_paths.vanilla(args.dsf)  # the original when a dsfforza install replaced it

    hosts = survey(args.dsf, args.lua, refresh=args.refresh)
    if args.cmd == "survey":
        cols = [
            "id",
            "class",
            "model",
            "category_name",
            "body",
            "doors",
            "wheels",
            "wheelbase",
            "track",
            "length",
            "height",
            "mass",
            "gauges",
            "engine",
            "drive",
            "year",
            "granular",
            "usable",
        ]
        lines = ["\t".join(cols)]
        for h in hosts:
            row = dict(
                h,
                engine=dsf_engine(h["stats"]).text(),
                drive=h["stats"].get("Drivetrain", ""),
                year=h["stats"].get("Year", ""),
                granular=int(h.get("sound", {}).get("granular", False)),
                usable="yes" if not h["problems"] else "; ".join(h["problems"]),
                gauges=",".join(map(str, h.get("gauges", []))),
            )
            lines.append("\t".join(str(row.get(c, "")) for c in cols))
        text = "\n".join(lines) + "\n"
        if args.tsv:
            args.tsv.write_text(text, encoding="utf-8")
            print(f"wrote {args.tsv} ({len(hosts)} vehicles, {sum(not h['problems'] for h in hosts)} usable)")
        else:
            sys.stdout.write(text)
        return
    if args.cmd == "roster":
        roster_table(hosts, args.roster, args.cache, args.tsv)
        return
    for text in args.cars:
        media, _, game = text.partition("@")
        game = game.upper() or None
        folder = None
        for g in [game] if game else ["FH1", "FM4"]:
            candidate = args.cache / g.lower() / media
            if candidate.exists():
                folder, game = candidate, g
                break
        car = forza_info(media, None, game, folder)
        print(describe(car))
        ranking = rank(car, hosts, args.allow_special, "sound" if args.sound else "host")
        for r in ranking[: args.top]:
            print("  " + host_line(r))
        print()


if __name__ == "__main__":
    sys.exit(main())
