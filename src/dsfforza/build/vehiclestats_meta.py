"""Host-free ``vehicleStats`` metadata derived from Forza ``gamedb.slt`` (Part of #903).

Replaces template ``266`` ASYM Desanne's inherited garage ``Tier``, ``Price``,
``OnlineGroup``, and display spec fields (``Year``, ``Cylinders``, ``Drivetrain``,
``Power*``, ``Torque*``, ``Weight*``) with values derived directly from Forza
``Data_Car`` / ``Data_Engine`` / ``List_UpgradeCarBodyWeight`` (plus optional
``handling_dsf.stat_bars``).

Domain classification and static RE evidence are recorded in
``research/vehiclestats-meta.md``:

- **Decodable / Forza-data-derived:** ``Year``, ``Cylinders``, ``Drivetrain``,
  ``PowerMetric`` / ``PowerImperial``, ``TorqueMetric`` / ``TorqueImperial``,
  ``WeightMetric`` / ``WeightImperial``.
- **Authored display / progression domains (AGENTS.md):**
  - ``Price`` and ``Tier`` are hand-authored garage progression values on 29
    round Willpower steps (``500..1,000,000``) and 5 discrete tiers (``1..5``);
    no game code computes them (``Driver.exe 1.04`` reads them in
    ``FUN_006C63D0``). Both are fitted with 2-feature OLS on
    ``[1, ln(BaseCost), ln(kW/t)]`` (zero tuned hyperparameters) with a
    vanilla-139 specs-only fallback when ``BaseCost <= 0``, and validated
    leave-one-model-out across all 48 vanilla/Forza pairs.
  - ``OnlineGroup`` is a hand-authored display-only category (never computed by
    game code; read only by online lobby browser ``FUN_006F07D0`` /
    ``FUN_006F3BC0``), mapped from Forza ``FamilyBodyID`` / ``CarTypeID`` /
    ``RegionID`` / ``EnginePlacementID`` / cylinder count and validated
    held-out on the 48 pairs (``research/vehiclestats-meta.md``).
"""

from __future__ import annotations

import argparse
import math
import sqlite3
import statistics
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from dsfforza.build import handling as H
from dsfforza.build import handling_dsf as HD

# Exact physical unit conversions (matching vanilla vehiclestats.lua ratios:
# PowerImperial/PowerMetric median 1.34143, TorqueImperial/TorqueMetric 0.73758,
# WeightImperial/WeightMetric 2.20462; research/vehiclestats-meta.md).
KW_TO_BHP = 1.0 / 0.745699872
NM_TO_LBFT = 0.737562149
KG_TO_LB = 2.20462262
MPH_TO_MPS = 0.44704

# FUN_006C40C0 copies Cylinders into a 16-byte buffer at VehicleInfo+0x70
# (15 ASCII chars + NUL; research/vehiclestats-meta.md).
MAX_CYLINDERS_LEN = 15

# DSF OnlineGroup localization string IDs decoded from Locale/English/loc.sp
# (read by FUN_006F07D0 / FUN_006F3BC0; research/vehiclestats-meta.md).
ONLINE_GROUPS: dict[str, str] = {
    "MUSCLE": "231202",
    "SALOON": "231203",
    "CLASSIC": "231204",
    "SPECIALITY": "231205",
    "LARGE": "231206",
    "SPORT": "231207",
    "EXOTIC": "231208",
}

# Exact 29 positive Willpower price steps present across the 139 selectable priced
# vanilla cars in vehiclestats.lua (excluding Tanner's story car [62] at Price=1
# and the 6 non-selectable cars at Price=0; research/vehiclestats-meta.md).
PRICE_GRID: tuple[int, ...] = (
    500,
    1000,
    2000,
    2500,
    3000,
    4000,
    5000,
    7500,
    8000,
    10000,
    15000,
    20000,
    30000,
    35000,
    40000,
    50000,
    70000,
    75000,
    80000,
    90000,
    100000,
    115000,
    130000,
    150000,
    200000,
    250000,
    500000,
    750000,
    1000000,
)

# Authored progression domain (AGENTS.md; research/vehiclestats-meta.md,
# "Held-out LOO validation"). 2-feature OLS on [1, ln(BaseCost), ln(kW/t)]
# fitted over the 47 priced vanilla/Forza pairs (no regularization hyperparameters).
# Held-out LOO over all 48 pairs (47 OLS + 1 unpriced F-350 via specs fallback):
#   Price (snapped to PRICE_GRID): median |log10| = 0.176 (1.50x), mean = 0.307,
#     Spearman rho = 0.854 (vs template 266 Price=0: 2.146 / 140x / rho 0.000;
#     raw BaseCost: 0.352 / 2.25x; vanilla median 10000: 0.903 / 8.00x).
#   Tier (rounded/clamped 1..5): MAE = 0.396, exact = 66.7% (32/48),
#     within 1 tier = 93.8% (45/48), Spearman rho = 0.770
#     (vs template 266 Tier=1: MAE 2.917, exact 4.2%, <=1 12.5%).
PRICE_OLS_FIT: tuple[float, float, float] = (-7.132589, 0.839236, 1.514393)
TIER_OLS_FIT: tuple[float, float, float] = (-7.486633, 0.370498, 1.351253)

# Specs-only fallback when Data_Car.BaseCost <= 0 or missing (7 of 721 FH1/FM4
# traffic cars). Ridge (lam = 1.0) over the 139 selectable priced vanilla cars on
# _specs_vector: [1, ln(kW), ln(max(200, kg)), (Year - 2000) / 10, is_FWD, is_AWD].
# Held-out LOO across all 48 pairs (leaving each pair's vanilla model out): Price
# median |log10| = 0.404 (2.54x), rho = 0.712; Tier MAE = 0.729, within 1 tier = 91.7%
# (research/vehiclestats-meta.md).
PRICE_SPECS_FALLBACK_FIT: tuple[float, ...] = (4.818346, 1.962429, -0.795356, -0.123287, -0.869609, 0.407404)
TIER_SPECS_FALLBACK_FIT: tuple[float, ...] = (-0.817279, 1.605600, -0.664962, -0.272030, -0.005082, 0.263516)

# Authored display-only OnlineGroup thresholds (AGENTS.md; research/vehiclestats-meta.md,
# "OnlineGroup authored-domain classification"):
# - LARGE_UTILITY_MASS_KG: separates heavy commercial vans/trucks/buses (2,532..5,000 kg)
#   from light passenger cars/wagons (798..1,837 kg) in Forza FamilyBodyID 1 (uncategorized
#   traffic) and 5 (wagons/vans), a 695 kg natural gap across all 721 cars.
# - MUSCLE_MIN_YEAR / CLASSIC_MAX_YEAR: strictly nested LOO over the 48 pairs selects
#   (1964, 1980) in 48/48 folds, scoring 38/48 (79.2%) vs 8/48 (16.7%) for template 266.
LARGE_UTILITY_MASS_KG = 2100.0
MUSCLE_MIN_YEAR = 1964
CLASSIC_MAX_YEAR = 1980

_LOG_PRICE_MIN = math.log(PRICE_GRID[0])
_LOG_PRICE_MAX = math.log(PRICE_GRID[-1])

_CONFIG_PREFIX = {"I": "L", "F": "H", "V": "V", "W": "W"}
_HYBRID_CONFIGS = frozenset({"SH", "PH", "SPH"})

# FH4 repurposed Data_Car.FamilyBodyID into 46 Horizon divisions (418 cars set to 1="None")
# and stores car divisions in CarBuckets / Data_Car_Buckets. Map each FH4 CarBucket to the
# FM4/FH1 FamilyBodyID equivalent used by classify_online_group() (5=hatch, 6=utility/large,
# 7=sedan, 10=coupe/sport/muscle/classic, 11=supercar/exotic, 12=race/rally/speciality).
# Cross-checked against the 28 DSF vanilla pairs present in FH4 (26/28 = 92.9% exact vs
# 4/28 = 14.3% with raw FamilyBodyID) and 220 overlapping FH4/FH1/FM4 cars (81.4% vs 15.5%).
FH4_BUCKET_TO_FAMILY: dict[int, int] = {
    11: 11,  # Modern Supercars
    12: 11,  # Retro Supercars
    13: 11,  # Hypercars
    14: 7,  # Retro Saloons
    16: 6,  # Vans and Utility
    17: 10,  # Retro Sports Cars
    18: 10,  # Modern Sports Cars
    19: 7,  # Super Saloons
    20: 10,  # Classic Racers (CarTypeID=3 race cars still route to SPECIALITY)
    21: 5,  # Cult Cars
    22: 10,  # Rare Classics
    23: 5,  # Hot Hatch
    24: 5,  # Retro Hot Hatch
    25: 5,  # Super Hot Hatch
    26: 12,  # Extreme Track Toys
    28: 10,  # Classic Muscle
    29: 10,  # Rods and Customs
    30: 10,  # Retro Muscle
    31: 10,  # Modern Muscle
    32: 12,  # Retro Rally
    33: 12,  # Classic Rally
    34: 12,  # Rally Monsters
    35: 7,  # Modern Rally
    36: 10,  # GT Cars
    37: 11,  # Super GT
    38: 6,  # Extreme Offroad
    39: 6,  # Sports Utility Heroes
    40: 6,  # Offroad
    41: 6,  # Offroad Buggies
    42: 10,  # Classic Sports Cars
    43: 11,  # Track Toys
    44: 10,  # Vintage Racers
    45: 6,  # Trucks
}


@dataclass(frozen=True)
class ForzaCarRecord:
    """Raw Forza ``gamedb.slt`` fields used to derive host-free ``vehicleStats`` metadata."""

    media: str
    year: int
    power_kw: float
    torque_nm: float
    mass_kg: float
    drivetrain: str
    base_cost: float
    car_engine_config: str | None = None
    engine_config: str | None = None
    cylinders: int = 0
    rotors: bool = False
    aspiration: str | None = None
    diesel: bool = False
    family_body_id: int = 0
    car_type_id: int = 1
    engine_placement_id: int = 1
    region_id: int = 0
    top_speed_mph: float = 0.0


@dataclass(frozen=True)
class VehicleStatsMeta:
    """Complete host-independent ``vehicleStats`` metadata for one ported car."""

    year: str
    cylinders: str
    drivetrain: str
    power_imperial: str
    power_metric: str
    torque_imperial: str
    torque_metric: str
    weight_imperial: str
    weight_metric: str
    online_group: str
    tier: int
    price: int
    speed: float | None = None
    strength: float | None = None
    drift: float | None = None

    def to_lua_fields(self) -> dict[str, object]:
        """Return camelCase fields accepted by ``tools/game/lua/dsfcars/register.lua``."""
        out: dict[str, object] = {
            "year": self.year,
            "cylinders": self.cylinders,
            "drivetrain": self.drivetrain,
            "powerImperial": self.power_imperial,
            "powerMetric": self.power_metric,
            "torqueImperial": self.torque_imperial,
            "torqueMetric": self.torque_metric,
            "weightImperial": self.weight_imperial,
            "weightMetric": self.weight_metric,
            "onlineGroup": self.online_group,
            "tier": self.tier,
            "price": self.price,
        }
        if self.speed is not None:
            out["speed"] = self.speed
        if self.strength is not None:
            out["strength"] = self.strength
        if self.drift is not None:
            out["drift"] = self.drift
        return out

    def to_vehiclestats(self) -> dict[str, object]:
        """Return PascalCase fields matching DSF's ``vehicleStats[id]`` table."""
        out: dict[str, object] = {
            "Year": self.year,
            "Cylinders": self.cylinders,
            "Drivetrain": self.drivetrain,
            "PowerImperial": self.power_imperial,
            "PowerMetric": self.power_metric,
            "TorqueImperial": self.torque_imperial,
            "TorqueMetric": self.torque_metric,
            "WeightImperial": self.weight_imperial,
            "WeightMetric": self.weight_metric,
            "OnlineGroup": self.online_group,
            "Tier": self.tier,
            "Price": self.price,
        }
        if self.speed is not None:
            out["Speed"] = self.speed
        if self.strength is not None:
            out["Strength"] = self.strength
        if self.drift is not None:
            out["Drift"] = self.drift
        return out


def format_cylinders(record: ForzaCarRecord) -> str:
    """Format DSF's ``Cylinders`` spec string from Forza engine metadata (<= 15 chars)."""
    car_cfg = (record.car_engine_config or "").strip()
    eng_cfg = (record.engine_config or car_cfg).strip()
    if car_cfg == "E" or eng_cfg == "E":
        return "Electric"

    cyl = max(0, int(record.cylinders))
    if record.rotors or eng_cfg == "Rotary":
        base = f"{cyl}-Rotor" if cyl > 0 else "Rotary"
    elif eng_cfg in _HYBRID_CONFIGS:
        # Hybrid car row with no distinct Data_Engine.ConfigID (avoid "SPH4 Hybrid").
        base = f"{cyl}-Cyl" if cyl > 0 else "Hybrid"
    else:
        prefix = _CONFIG_PREFIX.get(eng_cfg, eng_cfg)
        base = f"{prefix}{cyl}" if prefix and cyl > 0 else (prefix or "Unknown")

    asp = (record.aspiration or "Natural").strip()
    if record.diesel:
        suffix = " TD" if asp in ("Turbo", "Twin Turbo", "Quad Turbo") else " Diesel"
    elif asp == "Turbo":
        suffix = " Turbo"
    elif asp == "Twin Turbo":
        suffix = " BiTurbo"
    elif asp == "Quad Turbo":
        suffix = " QuadTurbo"
    elif asp in ("DSC", "CSC"):
        suffix = " S/Chgr"
    elif asp == "Both Turbo/SC":
        suffix = " Turbo/SC"
    else:
        suffix = ""

    if car_cfg in _HYBRID_CONFIGS and not suffix and base != "Hybrid":
        suffix = " Hybrid"

    result = f"{base}{suffix}"
    if len(result) > MAX_CYLINDERS_LEN:
        result = result[:MAX_CYLINDERS_LEN].rstrip()
    return result


def snap_price(raw_price: float) -> int:
    """Snap a continuous Willpower price prediction to DSF's 29-step ``PRICE_GRID`` in log space."""
    clamped = max(float(PRICE_GRID[0]), min(float(PRICE_GRID[-1]), float(raw_price)))
    log_v = math.log(clamped)
    return min(PRICE_GRID, key=lambda step: abs(math.log(step) - log_v))


def _specs_vector(power_kw: float, mass_kg: float, year: int, drivetrain: str) -> tuple[float, ...]:
    kw = max(1.0, float(power_kw))
    kg = max(200.0, float(mass_kg))
    drv = drivetrain.upper()
    return (
        1.0,
        math.log(kw),
        math.log(kg),
        (float(year) - 2000.0) / 10.0,
        1.0 if drv == "FWD" else 0.0,
        1.0 if drv in ("AWD", "4WD") else 0.0,
    )


def _dot(weights: tuple[float, ...], features: tuple[float, ...]) -> float:
    return sum(w * x for w, x in zip(weights, features, strict=True))


def predict_price(base_cost: float, power_kw: float, mass_kg: float, year: int, drivetrain: str) -> int:
    """Predict garage Willpower ``Price`` (snapped to ``PRICE_GRID``)."""
    kw = max(1.0, float(power_kw))
    kg = max(200.0, float(mass_kg))
    if base_cost > 0:
        features = (1.0, math.log(float(base_cost)), math.log(kw / (kg / 1000.0)))
        log_price = _dot(PRICE_OLS_FIT, features)
    else:
        features = _specs_vector(kw, kg, year, drivetrain)
        log_price = _dot(PRICE_SPECS_FALLBACK_FIT, features)
    clamped_log = max(_LOG_PRICE_MIN, min(_LOG_PRICE_MAX, log_price))
    return snap_price(math.exp(clamped_log))


def predict_tier(base_cost: float, power_kw: float, mass_kg: float, year: int, drivetrain: str) -> int:
    """Predict garage ``Tier`` in ``1..5``."""
    kw = max(1.0, float(power_kw))
    kg = max(200.0, float(mass_kg))
    if base_cost > 0:
        features = (1.0, math.log(float(base_cost)), math.log(kw / (kg / 1000.0)))
        raw = _dot(TIER_OLS_FIT, features)
    else:
        features = _specs_vector(kw, kg, year, drivetrain)
        raw = _dot(TIER_SPECS_FALLBACK_FIT, features)
    return max(1, min(5, int(round(raw))))


def classify_online_group(record: ForzaCarRecord) -> str:
    """Map Forza body/type/region/era metadata to DSF's authored ``OnlineGroup`` ID."""
    fb = record.family_body_id
    ct = record.car_type_id
    # SUVs/pickups/vans (FamilyBodyID=6) and heavy commercial vans/trucks/buses in
    # FamilyBodyID=1 (uncategorized traffic, incl. BUS_TOUR_12 with CarTypeID=3) or
    # FamilyBodyID=5 (GMC_Vandura_83). Checked before CarTypeID=(2, 3) so commercial
    # buses do not land in SPECIALITY, while light FamilyBodyID=1 traffic cars stay SALOON.
    if fb == 6 or (fb in (1, 5) and record.mass_kg >= LARGE_UTILITY_MASS_KG):
        return ONLINE_GROUPS["LARGE"]
    # Race / track cars (Forza CarTypeID 2 = Cup/Track, 3 = Race; FamilyBodyID >= 12 = race classes).
    if ct in (2, 3) or fb >= 12:
        return ONLINE_GROUPS["SPECIALITY"]
    # Supercars / hypercars (Forza FamilyBodyID 11).
    if fb == 11:
        return ONLINE_GROUPS["EXOTIC"]
    # American front-engine V8 coupes / convertibles from the muscle era onward (RegionID 3 = US).
    if (
        record.region_id == 3
        and record.engine_placement_id == 1
        and record.cylinders == 8
        and fb in (9, 10)
        and record.year >= MUSCLE_MIN_YEAR
    ):
        return ONLINE_GROUPS["MUSCLE"]
    if record.year <= CLASSIC_MAX_YEAR:
        return ONLINE_GROUPS["CLASSIC"]
    if fb in (8, 9, 10):
        return ONLINE_GROUPS["SPORT"]
    return ONLINE_GROUPS["SALOON"]


def _table_columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {row[1].lower() for row in con.execute(f"PRAGMA table_info({table})")}


def _query_db_record(con: sqlite3.Connection, media: str) -> tuple[ForzaCarRecord, bool] | None:
    car_cols = _table_columns(con, "Data_Car")
    if "medianame" not in car_cols:
        return None
    con.row_factory = sqlite3.Row
    tables = {r[0].lower() for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def opt(col: str, default: str = "NULL") -> str:
        return f'c."{col}"' if col.lower() in car_cols else default

    has_engine = "list_upgradeengine" in tables and "data_engine" in tables
    has_body_w = "list_upgradecarbody" in tables and "list_upgradecarbodyweight" in tables
    has_dt = "list_drivetype" in tables
    has_ec = "list_engineconfig" in tables
    has_cy = "list_cylinders" in tables
    has_asp = "list_aspiration" in tables
    has_buckets = "data_car_buckets" in tables

    eng_cols = _table_columns(con, "Data_Engine") if has_engine else set()
    select_parts = [
        'c."Id" AS Id',
        'c."MediaName" AS MediaName',
        f"{opt('Year', '2000')} AS Year",
        f"{opt('ClassID', '0')} AS ClassID",
        f"{opt('CarTypeID', '1')} AS CarTypeID",
        f"{opt('FamilyBodyID', '0')} AS FamilyBodyID",
        "cb.CarBucket AS CarBucket" if has_buckets else "NULL AS CarBucket",
        f"{opt('EnginePlacementID', '1')} AS EnginePlacementID",
        f"{opt('RegionID', '0')} AS RegionID",
        f"{opt('CurbWeight', '0')} AS CurbWeight",
        f"{opt('BaseCost', '0')} AS BaseCost",
        f"{opt('SimPeakPower', '0')} AS SimPeakPower",
        f"{opt('SimPeakTorque', '0')} AS SimPeakTorque",
        f"{opt('TopSpeed-mph', '0')} AS TopSpeedMph",
        f"{opt('DriveTypeID', '2')} AS DriveTypeID",
        f"{opt('IsDrivable', '1')} AS IsDrivable",
        f"{opt('IsSelectable', '1')} AS IsSelectable",
        "e.Diesel AS Diesel" if "diesel" in eng_cols else "0 AS Diesel",
        "e.Rotary AS Rotary" if "rotary" in eng_cols else "0 AS Rotary",
        "w.Mass AS BodyMass" if has_body_w else "NULL AS BodyMass",
        "dt.DriveType AS DriveTypeStr" if has_dt else "NULL AS DriveTypeStr",
        "ec_c.EngineConfig AS CarCfgStr" if has_ec else "NULL AS CarCfgStr",
        "ec_e.EngineConfig AS EngCfgStr" if (has_ec and has_engine) else "NULL AS EngCfgStr",
        "cy.Number AS NumCyl" if has_cy else "0 AS NumCyl",
        "cy.Rotors AS IsRotors" if has_cy else "0 AS IsRotors",
        "asp.Aspiration AS AspStr" if has_asp else "NULL AS AspStr",
    ]
    joins = []
    if has_engine:
        joins.append("LEFT JOIN List_UpgradeEngine ue ON ue.Ordinal = c.Id AND ue.IsStock = 1")
        joins.append("LEFT JOIN Data_Engine e ON e.EngineID = ue.EngineID")
    if has_body_w:
        joins.append("LEFT JOIN List_UpgradeCarBody ub ON ub.Ordinal = c.Id AND ub.IsStock = 1")
        joins.append("LEFT JOIN List_UpgradeCarBodyWeight w ON w.CarBodyID = ub.CarBodyID AND w.IsStock = 1")
    if has_dt:
        joins.append("LEFT JOIN List_DriveType dt ON dt.ID = c.DriveTypeID")
    if has_ec:
        joins.append("LEFT JOIN List_EngineConfig ec_c ON ec_c.ConfigID = c.EngineConfigID")
        if has_engine:
            joins.append("LEFT JOIN List_EngineConfig ec_e ON ec_e.ConfigID = e.ConfigID")
    if has_cy:
        cyl_expr = "COALESCE(e.CylinderID, c.CylinderID)" if has_engine else "c.CylinderID"
        joins.append(f"LEFT JOIN List_Cylinders cy ON cy.CylinderID = {cyl_expr}")
    if has_asp:
        asp_col = "c.AspirationTypeId" if "aspirationtypeid" in car_cols else "NULL"
        asp_expr = f"COALESCE(e.AspirationID_Stock, {asp_col})" if has_engine else asp_col
        joins.append(f"LEFT JOIN List_Aspiration asp ON asp.AspirationID = {asp_expr}")
    if has_buckets:
        joins.append("LEFT JOIN Data_Car_Buckets cb ON cb.CarId = c.Id")

    sql = f"SELECT {', '.join(select_parts)} FROM Data_Car c {' '.join(joins)} WHERE c.MediaName = ? COLLATE NOCASE LIMIT 1"
    row = con.execute(sql, (media,)).fetchone()
    if row is None:
        return None

    is_drivable = True if row["IsDrivable"] is None else bool(row["IsDrivable"])
    is_selectable = True if row["IsSelectable"] is None else bool(row["IsSelectable"])
    playable = is_drivable and is_selectable

    power_kw = float(row["SimPeakPower"] or 0.0) / 10.0
    torque_nm = float(row["SimPeakTorque"] or 0.0) * 100.0
    mass_kg = float(row["BodyMass"] or 0.0)
    if mass_kg <= 0.0:
        mass_kg = float(row["CurbWeight"] or 0.0) * 100.0
    drive = str(row["DriveTypeStr"] or H.DRIVE_TYPES.get(int(row["DriveTypeID"] or 2), "RWD")).upper()
    if drive == "4WD":
        drive = "AWD"
    record = ForzaCarRecord(
        media=str(row["MediaName"]),
        year=int(row["Year"] or 2000),
        power_kw=power_kw,
        torque_nm=torque_nm,
        mass_kg=mass_kg,
        drivetrain=drive,
        base_cost=float(row["BaseCost"] or 0.0),
        car_engine_config=row["CarCfgStr"],
        engine_config=row["EngCfgStr"],
        cylinders=int(row["NumCyl"] or 0),
        rotors=bool(row["Rotary"] or row["IsRotors"]),
        aspiration=row["AspStr"],
        diesel=bool(row["Diesel"]),
        family_body_id=(
            FH4_BUCKET_TO_FAMILY.get(int(row["CarBucket"] or 0), 1) if has_buckets else int(row["FamilyBodyID"] or 0)
        ),
        car_type_id=int(row["CarTypeID"] or 1),
        engine_placement_id=int(row["EnginePlacementID"] or 1),
        region_id=int(row["RegionID"] or 0),
        top_speed_mph=float(row["TopSpeedMph"] or 0.0),
    )
    return record, playable


def _resolve_dbs(dbs: list[Path] | None, game: str | None) -> list[Path]:
    if dbs is not None:
        return list(dbs)
    if game is not None:
        from dsfforza.build import fm4_dlc

        return [fm4_dlc.gamedb_path(game.upper())]
    return HD.default_dbs()


def _fill_missing_physics(record: ForzaCarRecord, media: str, db: Path) -> ForzaCarRecord:
    if record.power_kw > 0.0 and record.torque_nm > 0.0 and record.mass_kg > 0.0:
        return record
    car = H.load_forza(media, [db])
    peak_nm, _ = car.peak_torque
    peak_kw, _ = car.peak_power
    return ForzaCarRecord(
        media=record.media,
        year=record.year,
        power_kw=record.power_kw if record.power_kw > 0.0 else peak_kw,
        torque_nm=record.torque_nm if record.torque_nm > 0.0 else peak_nm,
        mass_kg=record.mass_kg if record.mass_kg > 0.0 else car.mass,
        drivetrain=record.drivetrain or car.drive,
        base_cost=record.base_cost,
        car_engine_config=record.car_engine_config,
        engine_config=record.engine_config,
        cylinders=record.cylinders,
        rotors=record.rotors,
        aspiration=record.aspiration,
        diesel=record.diesel,
        family_body_id=record.family_body_id,
        car_type_id=record.car_type_id,
        engine_placement_id=record.engine_placement_id,
        region_id=record.region_id,
        top_speed_mph=record.top_speed_mph if record.top_speed_mph > 0.0 else car.top_speed_mph,
    )


def load_forza_record(
    media: str,
    dbs: list[Path] | None = None,
    *,
    game: str | None = None,
) -> ForzaCarRecord:
    """Load a car's ``ForzaCarRecord`` from Forza ``gamedb.slt``.

    Prefers player-selectable rows (``IsDrivable=1`` and ``IsSelectable=1``) over
    non-selectable FH1 AI-traffic stubs when another database holds a playable row
    (matching ``forza_roster.choose_source``), falling back to a stub when no playable
    row exists in any database.
    """
    db_list = _resolve_dbs(dbs, game)
    fallback: tuple[ForzaCarRecord, Path] | None = None
    for db in db_list:
        con = sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            hit = _query_db_record(con, media)
        finally:
            con.close()
        if hit is None:
            continue
        record, playable = hit
        if playable:
            return _fill_missing_physics(record, media, db)
        if fallback is None:
            fallback = (record, db)
    if fallback is not None:
        return _fill_missing_physics(fallback[0], media, fallback[1])
    raise KeyError(f"{media}: not found in {[str(p) for p in db_list]}")


def _bars_from_record(record: ForzaCarRecord, vo3d_params: dict[int, float] | None) -> dict[str, float] | None:
    if record.power_kw <= 0.0 or record.torque_nm <= 0.0 or record.mass_kg <= 0.0:
        return None
    specs = HD.Specs(record.mass_kg, record.power_kw, record.torque_nm, record.drivetrain, float(record.year))
    if vo3d_params is not None:
        return HD.stat_bars(vo3d_params, specs)
    if record.top_speed_mph <= 0.0:
        return None
    p160 = H.world_speed(record.top_speed_mph * MPH_TO_MPS) / MPH_TO_MPS
    return HD.stat_bars({0: record.mass_kg, 160: p160}, specs)


def derive_from_record(
    record: ForzaCarRecord,
    *,
    bars: dict[str, float] | None = None,
    vo3d_params: dict[int, float] | None = None,
) -> VehicleStatsMeta:
    """Derive host-free ``VehicleStatsMeta`` purely from a ``ForzaCarRecord``."""
    kw = max(1.0, record.power_kw)
    nm = max(1.0, record.torque_nm)
    kg = max(200.0, record.mass_kg)
    resolved_bars = bars if bars is not None else _bars_from_record(record, vo3d_params)
    return VehicleStatsMeta(
        year=str(record.year),
        cylinders=format_cylinders(record),
        drivetrain=record.drivetrain,
        power_imperial=str(round(kw * KW_TO_BHP)),
        power_metric=str(round(kw)),
        torque_imperial=str(round(nm * NM_TO_LBFT)),
        torque_metric=str(round(nm)),
        weight_imperial=str(round(kg * KG_TO_LB)),
        weight_metric=str(round(kg)),
        online_group=classify_online_group(record),
        tier=predict_tier(record.base_cost, kw, kg, record.year, record.drivetrain),
        price=predict_price(record.base_cost, kw, kg, record.year, record.drivetrain),
        speed=resolved_bars.get("Speed") if resolved_bars else None,
        strength=resolved_bars.get("Strength") if resolved_bars else None,
        drift=resolved_bars.get("Drift") if resolved_bars else None,
    )


def derive(
    media: str,
    dbs: list[Path] | None = None,
    *,
    game: str | None = None,
    bars: dict[str, float] | None = None,
    vo3d_params: dict[int, float] | None = None,
) -> VehicleStatsMeta:
    """Load Forza metadata for ``media`` and derive host-free ``VehicleStatsMeta``."""
    record = load_forza_record(media, dbs, game=game)
    return derive_from_record(record, bars=bars, vo3d_params=vo3d_params)


def _spearman(xs: list[float], ys: list[float]) -> float:
    def _ranks(vals: list[float]) -> list[float]:
        order = sorted(range(len(vals)), key=lambda i: vals[i])
        out = [0.0] * len(vals)
        i = 0
        while i < len(vals):
            j = i
            while j + 1 < len(vals) and vals[order[j + 1]] == vals[order[i]]:
                j += 1
            avg = (i + j) / 2.0
            for k in range(i, j + 1):
                out[order[k]] = avg
            i = j + 1
        return out

    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = statistics.mean(rx), statistics.mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    den = math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))
    return num / den if den else 0.0


def _fit_linear(xs: list[list[float]], ys: list[float], ridge: float = 0.0) -> list[float]:
    k = len(xs[0])
    a = [[0.0] * k for _ in range(k)]
    for i in range(k):
        for j in range(i, k):
            val = sum(x[i] * x[j] for x in xs)
            if i == j and i > 0:
                val += ridge
            a[i][j] = val
            a[j][i] = val
    b = [sum(x[i] * y for x, y in zip(xs, ys, strict=True)) for i in range(k)]
    return HD._solve(a, b)


def run_loo(dbs: list[Path] | None = None, lua_path: Path | None = None) -> dict[str, float]:
    """Run held-out leave-one-model-out validation across all 48 vanilla/Forza pairs."""
    from dsfforza.build import host_select as HS

    db_list = list(dbs) if dbs is not None else HD.default_dbs()
    stats = H.lua_stats(lua_path or HS.DEFAULT_LUA)
    vanilla_priced = []
    for sid, entry in sorted(stats.items()):
        price = int(entry.get("Price", 0))
        if entry.get("Selectable") == "true" and price >= 500:
            vanilla_priced.append(
                (
                    sid,
                    price,
                    int(entry["Tier"]),
                    list(
                        _specs_vector(
                            float(entry["PowerMetric"]),
                            float(entry["WeightMetric"]),
                            int(entry["Year"]),
                            str(entry["Drivetrain"]),
                        )
                    ),
                )
            )

    pair_records = [
        (sid, media, stats[sid], load_forza_record(media, db_list)) for sid, media in sorted(HD.PAIRS.items())
    ]
    p_errs, p_facs, p_preds, p_acts = [], [], [], []
    t_errs, t_preds, t_acts = [], [], []
    cyl_hits = drv_hits = og_hits = 0

    for i, (sid, _media, entry, rec) in enumerate(pair_records):
        actual_p = int(entry["Price"])
        actual_t = int(entry["Tier"])
        meta = derive_from_record(rec)
        cyl_hits += meta.cylinders.lower() == str(entry["Cylinders"]).strip().lower()
        drv_hits += meta.drivetrain == str(entry["Drivetrain"]).strip()
        og_hits += meta.online_group == str(entry["OnlineGroup"]).strip()

        if rec.base_cost > 0:
            train = [r for j, (_, _, _, r) in enumerate(pair_records) if j != i and r.base_cost > 0]
            train_sids = [s for j, (s, _, _, r) in enumerate(pair_records) if j != i and r.base_cost > 0]
            x_tr = [[1.0, math.log(r.base_cost), math.log(r.power_kw / (r.mass_kg / 1000.0))] for r in train]
            wp = _fit_linear(x_tr, [math.log(int(stats[s]["Price"])) for s in train_sids], ridge=0.0)
            wt = _fit_linear(x_tr, [float(int(stats[s]["Tier"])) for s in train_sids], ridge=0.0)
            xf = [1.0, math.log(rec.base_cost), math.log(rec.power_kw / (rec.mass_kg / 1000.0))]
            pred_p = snap_price(math.exp(sum(w * x for w, x in zip(wp, xf, strict=True))))
            pred_t = max(1, min(5, int(round(sum(w * x for w, x in zip(wt, xf, strict=True))))))
        else:
            tr_v = [row for row in vanilla_priced if row[0] != sid]
            xv = [row[3] for row in tr_v]
            wp = _fit_linear(xv, [math.log(row[1]) for row in tr_v], ridge=1.0)
            wt = _fit_linear(xv, [float(row[2]) for row in tr_v], ridge=1.0)
            xf = list(_specs_vector(rec.power_kw, rec.mass_kg, rec.year, rec.drivetrain))
            pred_p = snap_price(math.exp(sum(w * x for w, x in zip(wp, xf, strict=True))))
            pred_t = max(1, min(5, int(round(sum(w * x for w, x in zip(wt, xf, strict=True))))))

        p_preds.append(float(pred_p))
        p_acts.append(float(actual_p))
        p_errs.append(abs(math.log10(pred_p / actual_p)))
        p_facs.append(max(pred_p / actual_p, actual_p / pred_p))
        t_preds.append(float(pred_t))
        t_acts.append(float(actual_t))
        t_errs.append(abs(pred_t - actual_t))

    n = len(pair_records)
    return {
        "n": float(n),
        "price_med_log10": statistics.median(p_errs),
        "price_med_factor": statistics.median(p_facs),
        "price_mean_log10": statistics.mean(p_errs),
        "price_spearman": _spearman(p_preds, p_acts),
        "tier_mae": statistics.mean(t_errs),
        "tier_exact": sum(e == 0 for e in t_errs) / n,
        "tier_within1": sum(e <= 1 for e in t_errs) / n,
        "tier_spearman": _spearman(t_preds, t_acts),
        "cylinders_exact": cyl_hits / n,
        "drivetrain_exact": drv_hits / n,
        "online_group_exact": og_hits / n,
    }


def fit_coefficients(
    dbs: list[Path] | None = None,
    lua_path: Path | None = None,
) -> dict[str, tuple[float, ...]]:
    """Refit the 4 shipped Price/Tier coefficient tuples from local vanilla + Forza data."""
    from dsfforza.build import host_select as HS

    db_list = list(dbs) if dbs is not None else HD.default_dbs()
    stats = H.lua_stats(lua_path or HS.DEFAULT_LUA)
    vanilla_priced = []
    for _sid, entry in sorted(stats.items()):
        price = int(entry.get("Price", 0))
        if entry.get("Selectable") == "true" and price >= 500:
            vanilla_priced.append(
                (
                    price,
                    int(entry["Tier"]),
                    list(
                        _specs_vector(
                            float(entry["PowerMetric"]),
                            float(entry["WeightMetric"]),
                            int(entry["Year"]),
                            str(entry["Drivetrain"]),
                        )
                    ),
                )
            )
    xv = [r[2] for r in vanilla_priced]
    wp_fb = _fit_linear(xv, [math.log(r[0]) for r in vanilla_priced], ridge=1.0)
    wt_fb = _fit_linear(xv, [float(r[1]) for r in vanilla_priced], ridge=1.0)

    priced_pairs = []
    for sid, media in sorted(HD.PAIRS.items()):
        rec = load_forza_record(media, db_list)
        if rec.base_cost > 0:
            priced_pairs.append((sid, rec))
    x47 = [[1.0, math.log(r.base_cost), math.log(r.power_kw / (r.mass_kg / 1000.0))] for _, r in priced_pairs]
    wp_ols = _fit_linear(x47, [math.log(int(stats[s]["Price"])) for s, _ in priced_pairs], ridge=0.0)
    wt_ols = _fit_linear(x47, [float(int(stats[s]["Tier"])) for s, _ in priced_pairs], ridge=0.0)
    return {
        "price_ols": tuple(round(x, 6) for x in wp_ols),
        "tier_ols": tuple(round(x, 6) for x in wt_ols),
        "price_fallback": tuple(round(x, 6) for x in wp_fb),
        "tier_fallback": tuple(round(x, 6) for x in wt_fb),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_show = sub.add_parser("show", help="print derived vehicleStats metadata for one Forza car")
    p_show.add_argument("--car", required=True, help="Forza MediaName (e.g. NIS_370Z_10)")
    p_show.add_argument("--game", choices=("FH1", "FM4"), help="restrict lookup to one Forza game's gamedb")
    sub.add_parser("loo", help="run 48-pair held-out LOO validation")
    sub.add_parser("survey", help="survey all cached FH1+FM4 cars")
    args = parser.parse_args(argv)

    if args.cmd == "show":
        meta = derive(args.car, game=args.game)
        for key, val in meta.to_vehiclestats().items():
            print(f"{key}: {val!r}")
        return 0
    if args.cmd == "loo":
        res = run_loo()
        print(
            f"48-pair held-out LOO (n={int(res['n'])}): "
            f"Price med_log10={res['price_med_log10']:.3f} ({res['price_med_factor']:.2f}x) "
            f"mean={res['price_mean_log10']:.3f} rho={res['price_spearman']:.3f} | "
            f"Tier MAE={res['tier_mae']:.3f} exact={res['tier_exact'] * 100:.1f}% "
            f"<=1={res['tier_within1'] * 100:.1f}% rho={res['tier_spearman']:.3f} | "
            f"Cyl={res['cylinders_exact'] * 100:.1f}% Drv={res['drivetrain_exact'] * 100:.1f}% "
            f"OG={res['online_group_exact'] * 100:.1f}%"
        )
        return 0
    from dsfforza import REPO
    from dsfforza.build import forza_roster as FR

    cached = FR.scan_cache(REPO / "out" / "cache")
    tiers: Counter[int] = Counter()
    prices: list[int] = []
    max_cyl = 0
    for media, rcar in sorted(cached.items()):
        source_game = rcar.sources[0].game if rcar.sources else None
        meta = derive(media, game=source_game)
        tiers[meta.tier] += 1
        prices.append(meta.price)
        max_cyl = max(max_cyl, len(meta.cylinders))
    prices.sort()
    print(
        f"Surveyed {len(prices)} cached cars: tiers={dict(sorted(tiers.items()))}, "
        f"price={prices[0]}..{int(statistics.median(prices))}..{prices[-1]}, max_cyl_len={max_cyl}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
