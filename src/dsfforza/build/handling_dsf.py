"""DSF-first handling: a ported car's VO3D from its host and Reflections' own fleet rules.

Driver: San Francisco's driving model is its own (arcade grip and slides, assists,
boost-friendly gearing). A ported car should drive like a car Reflections would have
made, so this starts from the host's complete VO3D (a vanilla car already tuned for
DSF, picked by src/dsfforza/build/host_select.py) and changes only what the car's real specs
say must change, by the rules the vanilla fleet itself follows:

    H  keep the host's value
    M  host value x (new mass / host mass)
    F  host value moved by the fleet model: a least-squares fit over the vanilla fleet
       of the parameter (log, when always positive) against the vehicleStats specs
       (log weight, log power, log torque, model year, FWD, AWD); the new value is
       the host's times exp(f(new) - f(host)), or plus f(new) - f(host)
    A  the fleet model's absolute prediction for the new car's specs
    N  the median of the feel-donor hosts (the host and the next FEEL_DONOR_COUNT - 1
       best-ranked hosts of the same drivetrain within FEEL_YEAR_WINDOW model years)
    Z  Forza-derived (src/dsfforza/build/handling.py, the old mapping)

and a few joint rules: gearing (G*: the host's gear set and its top-gear-to-limit
relation, re-solved for the new tyre, redline and top speed), the drive split (D)
and the CoG (C*). Which rule each parameter uses was chosen by the leave-one-out
test on the 48 vanilla cars that also exist in Forza (`loo`), see RULES and
research/handling.md.

    uv run dsff handling_dsf loo [--csv out.csv]          # the decisive offline check
    uv run dsff handling_dsf build --car NIS_370Z_10 [--host 227] [--exclude-self]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path

from dsfforza import REPO
from dsfforza.build import handling as H
from dsfforza.build import host_select as HS
from dsfforza.convert import vehicle_cameras
from dsfforza.formats.chnk import read_root
from dsfforza.formats.vehicle_mesh import payload

FLEET_CACHE = REPO / "out" / "cache" / "dsf-fleet.json"
FLEET_VERSION = 1
PAIRS = {
    227: "NIS_370Z_10",
    125: "ALF_8C_08",
    128: "ALF_MITO_09",
    134: "AST_RAPIDE_10",
    135: "AST_V12VANTAGE_10",
    139: "AUD_R8V10_10",
    255: "AUD_RS6_09",
    119: "AUD_S5_DLC",
    143: "AUD_TTRS_10",
    138: "AUD_Q7_09",
    279: "BEN_CONTINENTALSS_10",
    147: "CAD_CTSV_09",
    146: "CHE_CAMAROSS_69",
    161: "CHE_CORVETTE_60",
    160: "CHE_CHEVELLE_70",
    250: "CHE_VOLT_11",
    173: "DOD_CHALLENGERSRT8_09",
    175: "DOD_CHARGERRT_69",
    181: "DOD_RAMSRT10_06",
    182: "DOD_VIPERSRT10ACR_08",
    252: "FOR_F350SUPERDUTY_08",
    189: "FOR_GT_05",
    196: "FOR_TAURUSSHO_10",
    205: "JAG_ETYPE_61",
    206: "JAG_XFR_10",
    207: "JAG_XKRS_12",
    210: "LAM_COUNTACH_88",
    211: "LAM_DIABLOSV_97",
    212: "LAM_GALLARDOLP570_11",
    214: "LAM_LP6704SV_10",
    215: "LAM_MIURAP400_67",
    216: "LAM_MURCIELAGOLP640_07",
    217: "LAN_STRATOS_74",
    221: "MAS_GRANTURISMOS_10",
    224: "MCL_F1_93",
    225: "MCL_MP412C_11",
    226: "MER_SLR_05",
    228: "NIS_GTR_12",
    232: "PAG_ZONDACINQUE_09",
    233: "PON_GTOJUDGE_69",
    278: "PON_SOLSTICEGXP_09",
    241: "RUF_YELLOWBIRD_87",
    243: "RUF_RT12S_11",
    248: "SHE_COBRA427_65",
    257: "VW_BEETLE_68",
    275: "VW_SCIROCCOR_11",
    195: "FOR_RS200EVOLUTION_87",
    142: "AUD_SPORTQUATTRO_83",
}


def default_dbs() -> list[Path]:
    """out/db's gamedbs (dsff game_data prepare); FM4's with the DLC packs' rows when written
    (fm4_dlc.gamedb_path)."""
    from dsfforza.build import fm4_dlc

    return [fm4_dlc.gamedb_path(game) for game in ("FH1", "FM4")]


# Parameters set by other steps, tied to cameras/cockpit/damage/mirror/wheel visuals, or
# statically unread in Driver.exe 1.04 (538/559 are the cockpit driver hand-anchor offsets,
# steering_axle.py; 310/313/410/513 are dead; 433..435/438/443/451..456/458/540/542/546/547/
# 561/583/584/598/599/600/601 are cameras; 38/39/138/492/493/502..504 are damage/crush;
# 571..582 are wing-mirror pendulums; 585..595/604 are visual wheel kinematics/smoke/dually;
# research/handling.md, #903).
NOT_HANDLING = (
    set(range(300, 306))
    | set(range(327, 343))
    | set(range(571, 596))
    | set(H.DEAD_PIDS)
    | {
        38,
        39,
        138,
        394,
        395,
        396,
        430,
        431,
        432,
        433,
        434,
        435,
        438,
        443,
        451,
        452,
        453,
        454,
        455,
        456,
        458,
        492,
        493,
        502,
        503,
        504,
        535,
        536,
        537,
        538,
        540,
        542,
        546,
        547,
        549,
        550,
        551,
        552,
        553,
        554,
        559,
        561,
        583,
        584,
        598,
        599,
        600,
        601,
        604,
        605,
        606,
    }
)
GEAR_PIDS = (275, 276, 277, 278, 279, 280, 281, 282, 361)
# Feel weights for the LOO score (grip, slides, steering, assists, power, gearing, mass).
GROUPS = {
    "tyres": ((367, 368, 369, 376, 377, 378, 497, 517, 519, 520, 521, 525, 526, 529, 530, 531), 1.0),
    "steering": ((298, 379, 380, 381, 382, 383, 384, 385, 386, 387, 388, 389, 390, 391, 470), 1.0),
    "assists": ((24, 166, 239, 344, 345, 351, 352, 353, 354, 365, 366, 373, 374, 375, 393, 411, 496, 510, 511), 1.0),
    "suspension": ((1, 2, 3, 4, 25, 188, 292, 505, 506, 508), 1.0),
    "engine": ((18, 40, 42, 160, 183, 184, 186, 355, 356, 357, 358, 362, 516, 522, 523, 524, 569, 371), 1.0),
    "gearing": ((275, 276, 277, 278, 279, 280, 281, 282, 360, 361), 1.0),
    "body": ((0, 13, 15, 16, 17, 30, 32, 509), 1.0),
    "drivetrain set": ((371, 497, 516, 517, 519, 520, 521, 525, 526, 529, 530, 531), 1.0),
}
WEIGHT = {pid: w for pids, w in GROUPS.values() for pid in pids}
MISC_WEIGHT = 0.5


# --- specs ----------------------------------------------------------------------------


@dataclass
class Specs:
    weight: float  # kg
    power: float  # kW
    torque: float  # Nm
    drive: str  # FWD / RWD / AWD
    year: float

    def x(self) -> list[float]:
        return [
            1.0,
            math.log(self.weight),
            math.log(self.power),
            math.log(self.torque),
            (self.year - 2000) / 10,
            1.0 if self.drive == "FWD" else 0.0,
            1.0 if self.drive == "AWD" else 0.0,
        ]


def specs_from_stats(stats: dict) -> Specs | None:
    try:
        w, p, t = (float(stats[k]) for k in ("WeightMetric", "PowerMetric", "TorqueMetric"))
        year = float(stats.get("Year") or 2000)
    except (KeyError, ValueError, TypeError):
        return None
    if min(w, p, t) <= 0:
        return None
    drive = {"4WD": "AWD"}.get(stats.get("Drivetrain"), stats.get("Drivetrain") or "RWD")
    return Specs(w, p, t, drive, year)


def specs_from_forza(media: str, car: H.ForzaCar, dbs: list[Path] | None = None) -> Specs:
    """Real-world specs as vehicleStats states them: Data_Car SimPeakPower (100 W),
    SimPeakTorque (100 Nm), the vanilla body mass and year."""
    for db in dbs:
        con = sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)
        row = con.execute(
            "SELECT SimPeakPower, SimPeakTorque, Year FROM Data_Car WHERE MediaName = ? COLLATE NOCASE", (media,)
        ).fetchone()
        con.close()
        if row:
            peak_nm, _ = car.peak_torque
            kw, _ = car.peak_power
            return Specs(
                car.mass, row[0] / 10 if row[0] else kw, row[1] * 100 if row[1] else peak_nm, car.drive, row[2] or 2000
            )
    raise SystemExit(f"{media}: not in {dbs}")


# --- the vanilla fleet --------------------------------------------------------------------


_FLEET_MEMO: dict[tuple[str, str, int], dict[int, dict]] = {}


def load_fleet(dsf: Path | None = None, lua: Path = HS.DEFAULT_LUA, refresh: bool = False) -> dict[int, dict]:
    """Every vanilla base vehicle: VO3D, vehicleStats, hub geometry and host facts."""
    # The original archive when a dsfforza install replaced it (the installed one carries the
    # ported cars at IDs 1..40, which leaked into the fleet on 2026-10-22).
    dsf = HS.game_paths.vanilla(dsf, quiet=True)
    hosts = HS.survey(dsf, lua)
    stat = dsf.stat()
    # Not the path: dsff install reads the vanilla archive from the game folder the first time and
    # from its backup (dsfcars-backup) after, and a rewritten cache is a changed input of every car.
    key = f"{FLEET_VERSION}:{stat.st_size}:{int(stat.st_mtime)}"
    if FLEET_CACHE.exists() and not refresh:
        cache_path = str(FLEET_CACHE)
        try:
            cache_mtime = FLEET_CACHE.stat().st_mtime_ns
        except OSError:
            cache_mtime = -1
        memo_key = (cache_path, key, cache_mtime)
        if memo_key in _FLEET_MEMO:
            return _FLEET_MEMO[memo_key]
        try:
            data = json.loads(FLEET_CACHE.read_text())
        except (OSError, ValueError):  # cut short (written in place before): build it again
            data = {}
        if data.get("key") == key:
            fleet = {int(k): _thaw(v) for k, v in data["fleet"].items()}
            _FLEET_MEMO.clear()
            _FLEET_MEMO[memo_key] = fleet
            return fleet
    stats = H.lua_stats(lua) if lua and Path(lua).exists() else {}
    fleet = {}
    with dsf.open("rb") as stream:
        root = read_root(stream).entries
        for h in hosts:
            vo3d_entry, upvh_entry = H.host_entries(stream, root, h["id"])
            params = H.VO3D.parse(payload(stream, vo3d_entry)).params
            try:
                wheelbase, track, hub_y, mid = H.hub_geometry(payload(stream, upvh_entry))
            except (ValueError, statistics.StatisticsError):
                wheelbase, track, hub_y, mid = 0.0, 0.0, 0.0, 0.0
            fleet[h["id"]] = {
                "id": h["id"],
                "params": params,
                "stats": stats.get(h["id"], h["stats"]),
                "wheelbase": wheelbase,
                "track": track,
                "hub_y": hub_y,
                "axle_mid": mid,
                "wheels": h["wheels"],
                "category": h["category"],
                "model": h["model"],
                "problems": h["problems"],
            }
    # Atomic: out/cache is shared by every worktree's builds and port_batch workers read it.
    from dsfforza.build._fs import write_atomic

    FLEET_CACHE.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(FLEET_CACHE, json.dumps({"key": key, "fleet": fleet}).encode(), keep_if_locked=True)
    return fleet


def _thaw(v: dict) -> dict:
    v["params"] = {int(k): x for k, x in v["params"].items()}
    return v


def value(params: dict[int, float], pid: int) -> float:
    """The parameter as the engine sees it: the VO3D's value, else the exe default (not 0:
    research/handling.md, "Off road")."""
    if pid in params:
        return params[pid]
    return H.exe_default(pid)


def leave_out(base: dict[int, float], new: dict[int, float], pid: int, val: float) -> bool:
    """True when `val` is the engine's default for a parameter that neither the base VO3D
    nor an earlier rule sets (a set donor that leaves it out too): the VO3D then leaves it
    out as well and the engine uses its default, as on the donor. Writing the donor's
    absence as 0 cut the soft-ground traction (p526) of five ports to nothing."""
    return pid not in base and pid not in new and H.same_f32(val, H.exe_default(pid))


def fit_set(fleet: dict[int, dict]) -> list[dict]:
    """Cars the fleet models learn from: four wheels, specs known."""
    out = []
    for car in fleet.values():
        specs = specs_from_stats(car["stats"])
        if specs and car["wheels"] == 4:
            out.append({"id": car["id"], "x": specs.x(), "params": car["params"]})
    return out


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[p] = m[p], m[c]
        if abs(m[c][c]) < 1e-12:
            continue
        for r in range(n):
            if r != c:
                f = m[r][c] / m[c][c]
                for k in range(c, n + 1):
                    m[r][k] -= f * m[c][k]
    return [m[i][n] / m[i][i] if abs(m[i][i]) > 1e-12 else 0.0 for i in range(n)]


def _ridge_matrix(xs: list[list[float]], ridge: float) -> list[list[float]]:
    """Normal-equations matrix X^T X + ridge * n * diag(0, 1, ..., 1)."""
    k = len(xs[0])
    n = len(xs)
    a = [[0.0] * k for _ in range(k)]
    for i in range(k):
        xi = [x[i] for x in xs]
        for j in range(i, k):
            val = sum(a_v * b_v for a_v, b_v in zip(xi, (x[j] for x in xs))) if j != i else sum(a_v * a_v for a_v in xi)
            if i == j and i > 0:
                val += ridge * n
            a[i][j] = val
            a[j][i] = val
    return a


def ridge_fit(
    xs: list[list[float]], ys: list[float], ridge: float, *, _a: list[list[float]] | None = None
) -> list[float]:
    """Least squares of ys on xs (x[0] = 1, the intercept), `ridge` x n added to the
    diagonal of every slope."""
    k = len(xs[0])
    a = _ridge_matrix(xs, ridge) if _a is None else _a
    b = [sum(x[i] * y for x, y in zip(xs, ys)) for i in range(k)]
    return _solve(a, b)


# Largest log change rule F may make (+-0.5 -> 0.61x..1.65x). Handling values are an
# authored domain (AGENTS.md). Held out (research/handling.md, "Held-out validation of the
# handling fits", #517): chosen inside each fold of the nested leave-one-model-out from
# {0.1, 0.15, 0.22, 0.3, 0.5, none}, 0.5 wins in all 48/48 folds, improving held-out MAD
# error to p13 0.491 / p369 0.460 (against 0.508 / 0.475 with 0.22 and 0.597 / 0.594 for
# the host's values); across the 720 convertible roster cars it bounds 21 p13 and 3 p369
# extreme spec-difference outliers (max |d| 1.14 / 0.70) with 0 VO3D anomalies.
F_LIMIT = 0.5


class FleetModel:
    """Per-parameter least-squares fit over the fleet (ridge 1e-2 on the slopes): rules F
    (p13, p369) and A (p1, p2, p355, p366, p367), where the fleet puts a car of the port's
    specs. Handling values are an authored domain (AGENTS.md). Held out (research/handling.md,
    "Held-out validation of the handling fits", #516, #517, #522): refitted without each
    pair's model, mean MAD error over the 48 pairs p1 A 0.517, p2 A 0.566, p13 F 0.491,
    p355 A 0.684 (0.486 over 47 multi-gear pairs), p366 A 0.545, p367 A 0.401, p369 F 0.460,
    against 0.815, 0.822, 0.597, 0.747 (0.550), 0.683, 0.636, 0.594 for the host's values."""

    def __init__(self, rows: list[dict], exclude: set[int] = frozenset()):
        self.rows = [r for r in rows if r["id"] not in exclude]
        self.cache: dict[int, tuple[bool, list[float]]] = {}
        self._xs: list[list[float]] = [r["x"] for r in self.rows]
        self._a: list[list[float]] | None = _ridge_matrix(self._xs, 1e-2) if self._xs else None
        self._p358_beta: list[float] | None = None
        self._p358_ready: bool = False

    def p358_coefficients(self) -> list[float] | None:
        """Log-linear ridge fit (1e-3) of engine friction p358 on
        [1, ln(p18), ln(p42), ln(p0), ln(p523), ln(power_kW)] over multi-gear vanilla cars.
        In FUN_008C3CF0 net engine torque is 0.25*p18*curve(w) - p358*w, so p358 scales
        with p18*p523/p42 and shifts with mass and power class. Handling values are an
        authored domain (AGENTS.md). Held out (research/handling.md, "Held-out validation
        of the handling fits", #462): refitted without each pair's model, MAD 1.305 / 1.120
        (|log| mean 0.3074 / 0.2614) over 48 / 47 multi-gear pairs vs 1.495 / 1.314 for
        donor x p18, 1.354 / 1.170 for nested engine medoid and 1.501 / 1.320 for host
        (beats host 28/48, nested medoid 30/48); handling_sim 60-100 0.088/0.162 vs
        0.101/0.166, matched 60-150 0.156 vs 0.202 (7+/4-), v60 4.9/5.8 vs 5.0/5.9."""
        if not self._p358_ready:
            self._p358_ready = True
            xs, ys = [], []
            for r in self.rows:
                rp = r["params"]
                if value(rp, 282) <= 1.5:
                    continue
                p0, p18, p42, p523, p358 = (value(rp, k) for k in (0, 18, 42, 523, 358))
                if min(p0, p18, p42, p523, p358) > 0:
                    xs.append([1.0, math.log(p18), math.log(p42), math.log(p0), math.log(p523), r["x"][2]])
                    ys.append(math.log(p358))
            if len(xs) >= 6:
                self._p358_beta = ridge_fit(xs, ys, 1e-3)
        return self._p358_beta

    def predict_p358(self, p18: float, p42: float, p0: float, p523: float, power_kw: float) -> float | None:
        beta = self.p358_coefficients()
        if beta is None or min(p18, p42, p0, p523, power_kw) <= 0:
            return None
        x = [1.0, math.log(p18), math.log(p42), math.log(p0), math.log(p523), math.log(power_kw)]
        return math.exp(sum(b * xi for b, xi in zip(beta, x)))

    def coefficients(self, pid: int) -> tuple[bool, list[float]]:
        if pid not in self.cache:
            ys = [value(r["params"], pid) for r in self.rows]
            log = all(y > 0 for y in ys)
            if log:
                ys = [math.log(y) for y in ys]
            self.cache[pid] = (log, ridge_fit(self._xs, ys, 1e-2, _a=self._a))
        return self.cache[pid]

    def predict(self, pid: int, specs: Specs) -> float:
        log, beta = self.coefficients(pid)
        f = sum(b * x for b, x in zip(beta, specs.x()))
        return math.exp(f) if log else f

    def shift(self, pid: int, host_value: float, host: Specs, new: Specs) -> float:
        log, beta = self.coefficients(pid)
        d = sum(b * (xn - xh) for b, xn, xh in zip(beta, new.x(), host.x()))
        if log and host_value > 0:
            return host_value * math.exp(max(-F_LIMIT, min(F_LIMIT, d)))
        return host_value + d if not log else host_value


# --- rules ------------------------------------------------------------------------------

# Per-parameter rules for non-set handling parameters (Forza physical fields, standalone
# validated fits, and the 14 decoded non-set parameters of GROUPS: 1, 2, 13, 40, 183, 184,
# 186, 345, 366, 367, 368, 369, 505, 509, plus engine inertia 355). Handling values are an
# authored domain (AGENTS.md). Held out (research/handling.md, "Held-out validation of the
# handling fits", #516, #517, #522): truly nested leave-one-model-out selection (repeating
# F_LIMIT, feel-donor window, 10%-vs-H table rules over {M, F, A, Z, W}, inner-fold
# handling_sim 60-100 for p369, and p355 candidate choice strictly on the 47 inner pairs of
# each outer fold) selects F_LIMIT=0.5 (48/48), 5 feel hosts (48/48; 20y 30, 15y 11, 10y 7),
# 1 A (48/48, 0.517 vs 0.856 M / 0.815 H; static sag max 0.62 vs 0.75 of travel across 720
# roster cars), 2 A (48/48, 0.566 vs 0.752 M / 0.822 H), 13 F (48/48, 0.491 vs 0.597 H),
# 345 W (48/48, 0.751 vs 1.142 H), 366 A (48/48, 0.545 vs 0.683 H), 367 A (48/48, 0.401 vs
# 0.636 H), 368 M (48/48, 0.353 vs 0.646 H), 505 W (47/48, 0.763 vs 0.920 H), 509 H (48/48,
# 0.792 vs 0.851 M; beats M in handling_sim and in-game top speed), and 40/183/184/186 H
# (48/48); 369 keeps F (48/48 outer folds by inner-fold handling_sim 60-100 on the 47 inner
# pairs alone; MAD alone picks A 45/48, F 3/48; 0.460 vs 0.594 H). Engine inertia 355
# replaces failed rule R (0.845 / 0.650) with A (38/48 outer folds by inner-fold best-MAD
# over {R, H, medoid, donor*p18, A}, donor*p18 10/48; 10%-vs-H gate picks H 42/48, A 6/48;
# MAD 0.684 / 0.486 over 48 / 47 multi-gear pairs vs 0.714 / 0.517 nested medoid and
# 0.747 / 0.550 host; beats host on 26/48 and medoid on 28/48). Combined strictly nested
# OOF over all 48 pairs (151 scored pids, nesting all 14 non-set GROUPS rules incl. 345 W
# 48/48 and 505 W 47/48 + H 1/48 on Ford GT 189): weighted MAD 0.618 (median 0.572) for both
# p355 best-MAD and 10%-gated (descriptive fixed shipped 0.615 / 0.572) vs 0.640 (0.601)
# before and 0.678 (0.655) host; handling_sim 60-100 med/mean 0.110/0.167 (best-MAD) /
# 0.106/0.166 (10%-gated) / 0.104/0.166 (fixed shipped) [46/47] (matched 0.167/0.166/0.166
# vs 0.177 before, 0.218 host), 60-150 15/16 vs 13/16 before, v20 4.8/5.9 vs 5.4/5.9 before.
# Parameters not listed keep the host's (H) or their feel/drivetrain set.
RULES: dict[int, str] = {
    0: "Z",
    1: "A",
    2: "A",
    13: "F",
    15: "Z",
    16: "Z",
    17: "Z",
    18: "TP",
    42: "Z",
    160: "Z",
    355: "A",
    360: "Z",
    366: "A",
    367: "A",
    368: "M",
    369: "F",
    516: "Z",
    361: "GF",
    32: "CZ",
    30: "CY",
    345: "W",
    505: "W",
    # Steering lock (rule Z: Data_Car.SteerMaxAngle): the body's limit, not a feel value.
    # The port has Forza's body and wheels, and Forza leaves room in the arches for its
    # own lock only; the 72 cars whose host or steering donor had a larger one (40 or 45
    # deg against 30 or 36) turned their tyres into the arches. The engine
    # steers the front wheels by p298 x the input at walking pace, blends towards the
    # speed-sensitive angle (p379 x a tyre term) by 1 + p470 m/s and clamps at p298; the
    # steering wheel and hands turn by angle / p298 (FUN_008AF790), the same at any lock
    # (research/handling.md, "Steering lock").
    298: "Z",
}
# CoG height (rule CY): p30 = hub height + Forza CMHeight - drive tyre radius + 0.052 m.
# The CoG is the strongest predictor of handbrake rotation in game (with p32 and the yaw
# inertia). Vanilla p30 is whole centimetres, probably hand-set (#598), and no static
# reference explains the offset ("CoG height offset: static round"): an authored value.
# Held out (research/handling.md, "Held-out validation of the handling fits", #520): the
# offset refitted without each pair's model (median residual, 0.0488..0.0506) misses
# Reflections' p30 by 0.032 m on average (median 0.026, sd 0.041) over the 48 pairs,
# against 0.057 m with no offset and 0.036 m for the host's CoG over its own hubs.
COG_HEIGHT_OFFSET = 0.052
# On a host of the car's own model the vanilla VO3D is Reflections' version of the car:
# keep it, only follow the hubs (wheelbase, CoG offset scaled with it) and Forza's lock.
SAME_MODEL_RULES: dict[int, str] = {361: "GH", 32: "CH", 298: "Z"}


# Re-exported from handling.py (single held-out-validated definition shared by rule TP
# and --handling forza; research/handling.md, "Held-out validation of the handling fits", #516).
TORQUE_POWER_FIT = H.TORQUE_POWER_FIT
torque_power_rule = H.torque_power_rule


# vehicleStats stat bars (the HUD's Speed / Strength / Drift, Reflections' summary of a
# car), fitted over the 137 vanilla cars that have them. Leave-one-out mean absolute
# error 0.042, 0.041 and 0.127 (bar spread 0.24, 0.18, 0.28). P/W in kW per kg. The bars
# are an authored domain (AGENTS.md, "Authored domains"; research/handling.md, "DSF-first
# mapping"): this held-out-validated fit is their source.
BAR_FITS = {
    "Speed": (-0.6525, 0.0101, 0.0587),  # + p160 (mph), + ln(P/W)
    "Strength": (-2.1427, 0.3429),  # + ln(p0)
    "Drift": (1.2138, 0.2739, -0.3692, -0.1497),  # + ln(P/W), FWD, AWD
}


def stat_bars(params: dict[int, float], specs: Specs) -> dict[str, float]:
    pw = math.log(specs.power / specs.weight)
    s = BAR_FITS["Speed"]
    t = BAR_FITS["Strength"]
    d = BAR_FITS["Drift"]
    raw = {
        "Speed": s[0] + s[1] * value(params, 160) + s[2] * pw,
        "Strength": t[0] + t[1] * math.log(value(params, 0)),
        "Drift": d[0] + d[1] * pw + d[2] * (specs.drive == "FWD") + d[3] * (specs.drive == "AWD"),
    }
    return {k: round(min(1.0, max(0.05, v)), 2) for k, v in raw.items()}


TOP_RATIO = (1.0, 1.07)  # gearing rule GX (the leave-one-out check only; ports use GF)


def _mph_at_redline(rel: float, p361: float, p360: float, p42: float) -> float:
    return rel * p361 * p360 * p42 * math.pi / 30 * 2.23694


@dataclass
class Context:
    host: dict  # fleet record of the host (its vanilla VO3D and geometry)
    host_specs: Specs
    car: H.ForzaCar
    specs: Specs
    model: FleetModel
    neighbors: list[dict]  # fleet records of the next-best hosts (incl. the host)
    base: dict[int, float]  # the clone's current VO3D (host values plus earlier edits)
    scales: dict[int, float] | None = None  # fleet spread per parameter (for the feel medoid)
    same_model: bool = False  # the host is a vanilla version of this car
    family: bool = False  # the host is of the car's model family (host_select identity >= 30)
    drive_donor: dict | None = None  # best-ranked host with the car's drivetrain


TORQUE_SCALED = (355, 358)
# Drive split of an AWD port without an AWD host or drivetrain donor: the median front share
# of the 24 AWD vanilla cars. Held out (research/handling.md, "Held-out validation of the
# handling fits", #522): the median without each pair's model is 0.25 in every fold, and it
# misses Reflections' split by 0.036 on average over the 14 AWD pairs, against 0.043 for
# the 0.3 used before and 0.13 for Forza's own split (1 - RearToqueSplit). Every vanilla AWD
# car is a usable host, so every AWD port has an AWD drivetrain donor and this is a fallback
# only (no roster car reaches it).
AWD_SPLIT = 0.25
# Rule W: parameters Reflections set from the weight distribution (front share fw of the
# axle load, from p32: 0.5 + (p32 - axle midpoint) / wheelbase), fitted over the fleet.
# p345 is the base of the axle balance in FUN_008BD9B0 (r = -0.93 with fw, residual sd
# 0.015 over 137 cars): swapping a GT-R port's 0.58 for the vanilla 0.51 brought its
# handbrake rotation from 41 to 90 deg (vanilla 72 to 82). Held out (research/handling.md,
# "Held-out validation of the handling fits", #519): refitted without each vanilla model,
# the lines' residual sd is 0.0154 (p345) and 0.164 (p505) against 0.042 and 0.24 for the
# fleet median; on the 48 pairs, from Forza's front weight with the lines refitted without
# the pair's model, MAD error 0.775 / 0.778 (shipped clamp) and 0.751 / 0.763 (fold 5..95%)
# against 1.142 / 0.920 for the host's value and 1.159 / 0.941 for the set donor's.
WEIGHT_BALANCE = {345: (0.9448, -0.8298), 505: (3.035, -3.812)}


def candidates(ctx: Context, pid: int, new: dict[int, float]) -> dict[str, float]:
    """Every applicable rule's value for one parameter. `new` holds values decided
    so far (mass first)."""
    hv = value(ctx.base, pid)
    out = {"H": hv}
    host_mass = value(ctx.base, 0)
    mass = new.get(0, host_mass)
    if hv > 0:
        out["M"] = hv * mass / host_mass
    out["F"] = ctx.model.shift(pid, hv, ctx.host_specs, ctx.specs)
    if pid == 18:
        out["TP"] = torque_power_rule(ctx.car)
    if pid in WEIGHT_BALANCE:
        a, b_ = WEIGHT_BALANCE[pid]
        fw = min(max(ctx.car.front_weight, H.FRONT_WEIGHT_CLAMP[0]), H.FRONT_WEIGHT_CLAMP[1])
        out["W"] = a + b_ * fw
    if pid in TORQUE_SCALED and value(ctx.base, 18) > 0:
        # R: the fleet's median ratio to p18 (log p355 vs log p18: r = 0.78), times the new p18.
        ratios = sorted(
            value(r["params"], pid) / value(r["params"], 18) for r in ctx.model.rows if value(r["params"], 18) > 0
        )
        out["R"] = statistics.median(ratios) * new.get(18, value(ctx.base, 18))
    out["A"] = ctx.model.predict(pid, ctx.specs)
    if ctx.neighbors:
        out["N"] = statistics.median(value(n["params"], pid) for n in ctx.neighbors)
    return out


def forza_values(ctx: Context) -> dict[int, float]:
    """The old mapping (src/dsfforza/build/handling.py) on this host, as rule Z: only the parameters
    it derives."""
    host = H.Host(
        ctx.host["id"],
        H.VO3D(ctx.host["id"], dict(ctx.base)),
        ctx.car.wheelbase,
        ctx.host["track"],
        ctx.host["hub_y"],
        ctx.host["axle_mid"],
    )
    vo3d, changes = H.build_vo3d(host, ctx.car)
    out = {c.pid: vo3d.params[c.pid] for c in changes}
    # p160 is the car's top speed in world mph: FUN_008BC4D0 fades the throttle from 0.9 x
    # p160 and cuts it at p160 (x 0.447 m/s). The world speed the HUD and speedometer show
    # (FUN_008994F0) as Data_Car "TopSpeed-mph" (#462; the forza mapping's fit and its
    # 160 mph cap, which held every port under 160 world mph, 208 shown, are not used).
    out[160] = H.dsf_top_speed(ctx.car)
    # p516 is the shift time in s (FUN_008C2420 stores p516 x 25 physics steps of 0.04 s);
    # List_UpgradeDrivetrainTransmission.GearShiftTime, s.
    out[516] = ctx.car.shift_time
    return out


def gear_rule(ctx: Context, rule: str, p160: float, p42: float, p360: float, z: dict[int, float]) -> dict[int, float]:
    """GH: the host's gear set (count, ratios, reverse) with p361 re-solved so that top
    gear at redline sits at the same multiple of p160 as on the host. GZ: Forza's."""
    if rule == "GZ":
        return {pid: z[pid] for pid in GEAR_PIDS if pid in z}
    if rule == "GF":
        # Forza's gearbox: its gear count (at most DSF's six), ratios, reverse and final
        # drive, each gear's speed at the redline the world speed DSF shows as Forza's
        # (handling.dsf_gearbox).
        rels, reverse, p361 = H.dsf_gearbox(ctx.car)
        out = {361: p361, 275: reverse, 282: float(len(rels))}
        out.update({276 + i: r for i, r in enumerate(rels)})
        return out
    b = ctx.base
    if rule == "GX":
        # The host's gear count, spacing and top gear (at the host's multiple of p160);
        # first gear where Forza's first gear puts it.
        n = int(value(b, 282))
        host_top = _mph_at_redline(value(b, 276 + n - 1), value(b, 361), value(b, 360), value(b, 42))
        # Top gear at redline relative to p160: the host's, kept inside the fleet's
        # interquartile range 1.00..1.07 (a tall overdrive host made the Mito slow).
        top_mph = min(max(host_top / value(b, 160), TOP_RATIO[0]), TOP_RATIO[1]) * p160
        car = ctx.car
        first_mph = (
            car.redline
            * math.pi
            / 30
            * 2.23694
            * car.drive_radius
            / (car.gears[0] * car.final_drive)
            * p42
            / car.redline
        )
        first_mph = min(first_mph, top_mph)
        unit = _mph_at_redline(1.0, 1.0, p360, p42)
        host_rels = [value(b, 276 + i) / value(b, 276 + n - 1) for i in range(n)]
        if n == 1 or not 0 < host_rels[0] < 1:
            rels = [1.0] * n if n == 1 else [(first_mph / top_mph) ** (1 - i / (n - 1)) for i in range(n)]
        else:
            # The host's spacing (log ratios relative to top gear), stretched to the new first gear.
            k = math.log(first_mph / top_mph) / math.log(host_rels[0])
            rels = [r**k for r in host_rels]
        out = {361: top_mph / unit}
        out.update({276 + i: r for i, r in enumerate(rels)})
        return out
    n = int(value(b, 282))
    top = value(b, 276 + n - 1)
    host_top = _mph_at_redline(top, value(b, 361), value(b, 360), value(b, 42))
    ratio = host_top / value(b, 160)
    p361 = ratio * p160 / _mph_at_redline(top, 1.0, p360, p42)
    return {361: p361}


# Feel groups: coherent sets a designer tunes together. With feel="medoid" each set is
# taken whole from one car among the best-ranked hosts of the same drivetrain and era
# (FEEL_DONOR_COUNT hosts within FEEL_YEAR_WINDOW years), the one closest to the others
# (so a single odd host doesn't decide the feel, and no set is mixed from several cars).
# Handling values are an authored domain (AGENTS.md). Held out (research/handling.md,
# "Held-out validation of the handling fits", #522): nested leave-one-model-out selection
# chooses 5 hosts in all 48/48 folds (20 years in 30 folds, 15 in 11, 10 in 7), held-out
# feel-set error 0.470 (0.466 fixed at 5h/20y) against 0.525 for 3 hosts / 10 years and
# 0.610 for the host's own sets (beats host on 33/48, 3h/10y on 29/48); verified in game
# on handbrake flicks and drift recovery across the 6-car paired VM dyno suite.
FEEL_DONOR_COUNT = 5
FEEL_YEAR_WINDOW = 20
# Aero drag (p509) median over the closest DRAG_DONOR_COUNT same-drivetrain neighbors
# (within FEEL_YEAR_WINDOW years, keeping host on same-model / family hosts). Handling
# values are an authored domain (AGENTS.md). Held out (research/handling.md, "Held-out
# validation of the handling fits", #462): cuts p509 MAD error from 0.792 (host H) to
# 0.671 (-15.3%, MAE 0.01106 vs 0.01317) across the 48 pairs, cuts matched 60-150 from
# 0.240 to 0.201 (5+/2-), and filters high-drag host outliers such as 127 Giulietta
# (0.035) on FWD ports while staying tighter in body/aero class than the 5-host median.
DRAG_DONOR_COUNT = 3
FEEL_GROUPS = {
    "steering": (298, 379, 380, 381, 382, 383, 384, 385, 386, 387, 388, 389, 390, 391, 470),
    "assists": (344, 345, 351, 352, 353, 354, 373, 374, 375, 411, 496, 510, 511),
    "tyre_falloff": (376, 377, 378),
    "suspension": (3, 4, 25, 188, 292, 505, 506, 507, 508),
    # Engine dynamics: rev-up inertia and friction, clutch, rev limiter. With the shift
    # time (drivetrain set) these decide the launch: the GT-R on the RUF CTR3 host got
    # its 0-30 mph back from 1.38 to 0.73 s with 228's 355, 356, 358 and 516 (run
    # 20261022-073627), while its drivetrain set, CoG and tyre stiffness did nothing.
    "engine": (355, 356, 357, 358, 359, 362, 364, 569),
    # Torque curve shape (p522 idle, p523 redline, p524 peak position): taken whole from
    # the 5-host feel medoid so single-host curve outliers (e.g. 127 Giulietta p524=0.316,
    # 255 RS6 p523=0.417, 206 XF-R p524=0.350) do not starve ported cars at high rpm.
    # Handling values are an authored domain (AGENTS.md). Held out (research/handling.md,
    # "Held-out validation of the handling fits", #462): cuts MAD on all three knots over
    # the 48 pairs (p522 0.540->0.474, p523 0.893->0.785, p524 1.031->0.871) and raises
    # 5h/20y nested feel selection from 30/48 to 38/48 folds.
    "torque_curve": (522, 523, 524),
}


# Drivetrain set: what DSF sets differently for AWD, RWD and FWD cars (fleet survey,
# research/handling.md): the drive split, the handbrake grip (p530 is 0 on every AWD
# and FWD car, 0.15..0.5 on RWD), the rear lateral scale and combined-slip
# shaping (517, 519..521, 525, 526, used together on AWD cars), 497 (read with the
# drive split in FUN_008C0DF0). Taken whole from the best-ranked host with the car's
# own drivetrain, with the launch/burnout block (24, 166, 239, 365, 393, FUN_008BCBB0):
# taken with the other assists from a RWD donor it cost the FWD Mito 1.5 s to 60 mph.
# The shift time (p516) is not in the group: it follows the fleet model (rule A); taken
# from a donor, the GT-R got the R33 drift car's 0.25 s and launched slowly.
DRIVE_GROUP = (371, 497, 517, 519, 520, 521, 525, 526, 529, 530, 531, 24, 166, 239, 365, 393)

# Authored handling parameters outside RULES/FEEL_GROUPS/DRIVE_GROUP: taken as the 5-neighbor
# median in host-free synthesize_vo3d() (48-pair held-out LOO: weighted MAD 0.5681 vs 0.5938
# current host, handling_sim 60-100 0.1375 vs 0.1386; research/handling.md, #903).
MISC_HANDLING_PIDS = (14, 40, 183, 184, 185, 186, 527, 528, 532)

# Coherent non-handling visual/camera/mirror/wheel-kinematics/damage sets synthesized from
# the 5-neighbor catalog medoid in synthesize_vo3d() (zero UPVH template dependency; beats
# both template 266 and single donor order[0] on 9/10 groups across the 48 pairs;
# research/handling.md, #903).
SYNTH_NON_HANDLING_SETS: dict[str, tuple[int, ...]] = {
    "chase_pos": (301, 302, 304),
    "chase_piv_z": (598,),
    "cockpit_rear_z": (452, 453, 455),
    "cockpit_look": (458, 542, 583, 584),
    "bonnet_pos": (535, 536, 537),
    "bonnet_rear": (546, 547),
    "mirrors": tuple(range(571, 583)),
    "wheel_front": tuple(range(585, 591)),
    "wheel_rear": (591, 592, 593),
    "crush_zone": (38, 39, 492, 493),
    "damage_other": (138, 502, 504),
}


def _medoid_of(cands: list[dict], pids: tuple[int, ...], scales: dict[int, float]) -> dict:
    if len(cands) < 3 or not scales:
        return cands[0]

    def dist(a: dict, b: dict) -> float:
        return sum(abs(value(a["params"], p) - value(b["params"], p)) / scales.get(p, 1.0) for p in pids)

    return min(cands, key=lambda c: (sum(dist(c, o) for o in cands), c["id"] != cands[0]["id"]))


def feel_donor(ctx: Context, pids: tuple[int, ...]) -> dict:
    cands = ctx.neighbors
    if len(cands) < 3 or not ctx.scales:
        return ctx.host
    return _medoid_of(cands, pids, ctx.scales)


def _aero_drag_median(ctx: Context) -> float | None:
    """Median p509 over the closest DRAG_DONOR_COUNT feel neighbors (keeps host when fewer)."""
    nbs = ctx.neighbors[:DRAG_DONOR_COUNT]
    if len(nbs) < DRAG_DONOR_COUNT:
        return None
    return statistics.median(value(n["params"], 509) for n in nbs)


def _engine_friction(ctx: Context, new: dict[int, float]) -> tuple[float, str] | None:
    """Engine friction p358 from the fleet's multi-gear log-linear fit on
    (p18, p42, p0, p523, power_kW) (FleetModel.predict_p358; research/handling.md, #462).
    Replaces drivetrain-donor p18 scaling, which ignored redline p42 and copied high-friction
    civilian/economy donors (e.g. 274 Scirocco Civ, 179 Neon, 258 Beetle Conv) onto faster
    high-revving ports. Falls back to donor (p18/p42) scaling on tiny synthetic test fleets."""
    b = ctx.base
    p0 = new.get(0, value(b, 0))
    p18 = new.get(18, value(b, 18))
    p42 = new.get(42, value(b, 42))
    p523 = new.get(523, value(b, 523))
    pred = ctx.model.predict_p358(p18, p42, p0, p523, ctx.specs.power)
    if pred is not None:
        return pred, "engine friction fit"
    donor = ctx.drive_donor or ctx.host
    p18_donor, p42_donor = value(donor["params"], 18), value(donor["params"], 42)
    if p18_donor > 0 and p42 > 0:
        return (
            value(donor["params"], 358) * (p18 / p18_donor) * (p42_donor / p42),
            f"engine set from {donor['id']} x p18/p42",
        )
    return None


def build(
    ctx: Context,
    rules: dict[int, str] | None = None,
    feel: str = "host",
    drive_set: bool = True,
    engine_scale: bool = True,
) -> tuple[dict[int, float], list[tuple[int, float, float, str]]]:
    """The new VO3D parameters and the changes (pid, old, new, rule). feel: "host" keeps
    the host's steering, assists, tyre falloff and suspension geometry; "medoid" takes
    each set from the most typical of the FEEL_DONOR_COUNT best hosts (FEEL_GROUPS)."""
    if rules is None:
        rules = SAME_MODEL_RULES if ctx.same_model else RULES
    if ctx.same_model or ctx.family:
        feel = "host"  # a sibling's own sets beat any blend (LOO: 214 on 216, 275 on 274)
    b = ctx.base
    z = forza_values(ctx)
    new: dict[int, float] = {}
    changes = []

    def put(pid: int, val: float, rule: str) -> None:
        if leave_out(b, new, pid, val):
            return
        new[pid] = float(val)
        changed = (
            not H.same_f32(val, value(b, pid))
            if pid in H.BOOL_PIDS
            else abs(val - value(b, pid)) > 1e-9 * max(1.0, abs(val))
        )
        if changed:
            changes.append((pid, b.get(pid), float(val), rule))

    def apply(pid: int) -> None:
        rule = rules.get(pid, "H")
        if rule == "Z":
            if pid in z:
                put(pid, z[pid], "Z")
            return
        c = candidates(ctx, pid, new)
        if rule in c:
            put(pid, c[rule], rule)

    apply(0)
    for pid in sorted(set(b) | set(rules) | set(z)):
        if pid in NOT_HANDLING or pid in GEAR_PIDS or pid in (0, 32, 371, 392, 360, 42, 160):
            continue
        apply(pid)
    for pid in (360, 42, 160):
        apply(pid)
    if feel == "medoid":
        for group, pids in FEEL_GROUPS.items():
            donor = feel_donor(ctx, pids)
            if donor["id"] != ctx.host["id"]:
                for pid in pids:
                    if rules.get(pid, "H") == "H":
                        put(pid, value(donor["params"], pid), f"{group} from {donor['id']}")
        drag = _aero_drag_median(ctx) if rules.get(509, "H") == "H" else None
        if drag is not None:
            put(509, drag, f"aero drag median of {DRAG_DONOR_COUNT} hosts")
    # Engine friction follows the torque, redline, curve, mass and power it spins against
    # (p355 uses validated rule A in RULES; research/handling.md, #462).
    if engine_scale and not ctx.same_model:
        fric = _engine_friction(ctx, new)
        if fric is not None:
            put(358, fric[0], fric[1])
    drive_group = DRIVE_GROUP if drive_set else ()
    donor = ctx.drive_donor
    if drive_group and donor is not None and donor["id"] != ctx.host["id"]:
        for pid in drive_group:
            put(pid, value(donor["params"], pid), f"drivetrain set from {donor['id']}")
    p160, p42, p360 = new.get(160, value(b, 160)), new.get(42, value(b, 42)), new.get(360, value(b, 360))
    for pid, val in gear_rule(ctx, rules.get(361, "GH"), p160, p42, p360, z).items():
        put(pid, val, rules.get(361, "GH"))
    # Drive split: the car's drivetrain; an AWD car keeps an AWD host's split, else the fleet's.
    host_drive = ctx.host_specs.drive if ctx.host_specs else "RWD"
    if drive_group and donor is not None and (specs_from_stats(donor["stats"]) or ctx.specs).drive == ctx.specs.drive:
        pass  # the drive split came with the drivetrain set
    elif ctx.specs.drive == "FWD":
        put(371, 1.0, "D")
    elif ctx.specs.drive == "RWD":
        put(371, 0.0, "D")
    else:
        put(371, value(b, 371) if host_drive == "AWD" and value(b, 371) > 0 else AWD_SPLIT, "D")
    put(392, ctx.car.wheelbase, "Forza wheelbase (hub patch)")
    # CoG fore/aft: the host's offset from its axle midpoint, scaled to the new wheelbase
    # (CH), or Forza's weight distribution (CZ).
    if rules.get(32, "CH") == "CZ":
        put(32, z.get(32, value(b, 32)), "CZ")
    else:
        hw = value(b, 392) or ctx.host["wheelbase"]
        put(32, ctx.host["axle_mid"] + (value(b, 32) - ctx.host["axle_mid"]) * ctx.car.wheelbase / hw, "CH")
    if rules.get(30) == "CY" and not ctx.same_model:
        cy = ctx.host["hub_y"] + ctx.car.cm_height - ctx.car.drive_radius + COG_HEIGHT_OFFSET
        put(30, cy, "CY")
        put(599, vehicle_cameras.chase_pivot_y_for_cog(cy), "CY (p599 = p30, FUN_005B0400)")
    # Statically decoded visual / camera / orientation parameters (research/handling.md, #903):
    # - p595: FUN_00873B00 wheel lateral flex scale, 0.5 on 150/150 vanilla vehicles.
    # - p512: FUN_008BEE70 engine torque reaction axis from Forza EngineMountingDirection
    #   (48/48 exact match on vanilla/Forza pairs).
    # - p591..593: FUN_00873B00 solid rear axle visual camber (0, -1, 0) when Forza marks
    #   SuspensionPhysicsTypeID == 1 or CamberChangeRatioCompression == 0.0 on the stock rear axle.
    # - p452, p455: FUN_005B6420 cockpit look-back Y aligned to cockpit forward head Y (p431/p434).
    # - p503 (0.9) & p561 (0.0): universal vanilla fire threshold (145/147) & linear cockpit curve (142/150).
    # - DONOR_QUIRK_PIDS: restore Driver.exe FUN_0088AC20 defaults on unrelated hosts.
    put(595, H.WHEEL_LATERAL_FLEX_SCALE, "FUN_00873B00 visual wheel lateral flex scale (150/150 vanilla)")
    if not ctx.same_model:
        rock = H.engine_rock_angle(ctx.car)
        if rock is not None:
            put(512, rock, f"Forza EngineMountingDirection={ctx.car.engine_mounting}")
        if ctx.car.rear_solid_axle and value(b, 592) >= 0:
            put(591, 0.0, "Forza solid rear axle (SuspensionPhysicsTypeID=1 or CamberChangeRatioCompression=0)")
            put(592, -1.0, "Forza solid rear axle (SuspensionPhysicsTypeID=1 or CamberChangeRatioCompression=0)")
            put(593, 0.0, "Forza solid rear axle (SuspensionPhysicsTypeID=1 or CamberChangeRatioCompression=0)")
        for pid, val in vehicle_cameras.cockpit_rear_vertical_from_head(b).items():
            put(pid, val, "FUN_005B6420 cockpit look-back Y = head Y")
    if not (ctx.same_model or ctx.family):
        put(503, H.ENGINE_FIRE_DAMAGE_THRESHOLD, "FUN_00885E80 fire threshold (145/147 powered vanilla)")
        put(561, H.CAMERA_HEAD_SPEED_CURVE, "FUN_005B6660 linear cockpit speed curve (142/150 vanilla)")
        for pid in sorted(H.DONOR_QUIRK_PIDS):
            if pid in b:
                put(pid, H.exe_default(pid), "FUN_0088AC20 default (drop donor quirk)")
    return new, changes


def context(
    host_id: int,
    media: str,
    fleet: dict[int, dict],
    ranking_ids: list[int] | None = None,
    exclude: set[int] = frozenset(),
    base: dict[int, float] | None = None,
    car: H.ForzaCar | None = None,
    dbs: list[Path] | None = None,
    same_model: bool = False,
    gamedbs: dict[str, Path] | None = None,
) -> Context:
    dbs = dbs or default_dbs()
    car = car or H.load_forza(media, dbs)
    specs = specs_from_forza(media, car, dbs)
    host = fleet[host_id]
    host_specs = specs_from_stats(host["stats"]) or specs
    model = FleetModel(fit_set(fleet), exclude)

    # Set donors: the host and the next FEEL_DONOR_COUNT - 1 best-ranked hosts of the car's
    # drivetrain within FEEL_YEAR_WINDOW model years (validated held out, #522; see
    # FEEL_DONOR_COUNT / FEEL_YEAR_WINDOW above).
    def fits(i: int) -> bool:
        st = specs_from_stats(fleet[i]["stats"])
        return st is not None and st.drive == specs.drive and abs(st.year - specs.year) <= FEEL_YEAR_WINDOW

    ids = ranking_ids or [host_id]
    neighbors = [fleet[host_id]] + [fleet[i] for i in ids if i != host_id and fits(i)][: FEEL_DONOR_COUNT - 1]
    rows = fit_set(fleet)
    scales = {pid: _scale(rows, pid) for pid in {p for g in FEEL_GROUPS.values() for p in g}}
    info = HS.forza_info(media, gamedbs=gamedbs)
    hrec = next((h for h in HS.survey() if h["id"] == host_id), None)
    family = bool(hrec) and HS.identity_score(hrec, info)[0] >= 30
    drive_donor = None
    for i in ranking_ids or [host_id]:
        donor_specs = specs_from_stats(fleet[i]["stats"]) if i in fleet else None
        if (i == host_id and host_specs.drive == specs.drive) or (donor_specs and donor_specs.drive == specs.drive):
            drive_donor = fleet[i]
            break
    return Context(
        host,
        host_specs,
        car,
        specs,
        model,
        neighbors,
        dict(base if base is not None else host["params"]),
        scales,
        same_model,
        family,
        drive_donor,
    )


def apply(
    base: dict[int, float], host_id: int, media: str, dbs: list[Path], feel: str = "medoid", log=print, *, fh4=False
) -> tuple[dict[int, float], dict]:
    """port_car's entry point: the clone's VO3D (host values plus earlier edits) in, the
    DSF-first VO3D out, with a report."""
    fleet = load_fleet()
    car = H.load_forza(media, dbs)
    gamedbs = {"FH4": dbs[0]} if fh4 else None
    order, same = ranked_hosts(media, gamedbs=gamedbs)
    # DSF_HANDLING_LOO=1 (test builds): treat the car as absent from DSF, as the
    # leave-one-out check does: no vanilla version of it among the feel donors, fleet
    # fits without it.
    loo = os.environ.get("DSF_HANDLING_LOO") == "1"
    ranking = [host_id] + [i for i in order if i != host_id and not (loo and i in same)]
    ctx = context(
        host_id,
        media,
        fleet,
        ranking,
        base=base,
        car=car,
        dbs=dbs,
        exclude=same if loo else frozenset(),
        same_model=host_id in same and not loo,
        gamedbs=gamedbs,
    )
    rules = None
    if fh4 and car.top_speed_mph <= 0:
        # Data_Car has zero for a missing speed (research/fh4-handling.md).
        # Keep the existing host limit alone, never set a zero throttle cut.
        rules = (SAME_MODEL_RULES if ctx.same_model else RULES) | {160: "H"}
        log("  handling: no positive TopSpeed-mph, keeping host p160")
    new, changes = build(ctx, rules=rules, feel=feel)
    out = dict(base)
    out.update(new)
    # Strip statically unread VO3D parameters (Driver.exe 1.04 never reads them outside debug
    # VEdit), unused upper gear slots above p282, and donor-quirk entries restored to defaults.
    for pid in H.DEAD_PIDS:
        out.pop(pid, None)
    if not ctx.same_model:
        n_gears = max(1, int(value(out, 282)))
        for gpid in range(276 + n_gears, 282):
            out.pop(gpid, None)
    if not (ctx.same_model or ctx.family):
        for pid in H.DONOR_QUIRK_PIDS:
            if pid in out and H.same_f32(out[pid], H.exe_default(pid)):
                out.pop(pid, None)
    donors = sorted({rule.split(" from ")[1] for _, _, _, rule in changes if " from " in rule})
    log(
        f"  handling (dsf): {len(changes)} parameters changed on host {host_id}"
        + (" (same model: vanilla values kept)" if ctx.same_model else "")
        + (f", feel sets from {', '.join(donors)}" if donors else "")
        + f"; {car.mass:.0f} kg, {car.drive}, {ctx.specs.power:.0f} kW, {ctx.specs.torque:.0f} Nm"
    )
    bars = stat_bars(out, ctx.specs)
    log(f"  handling (dsf): stat bars Speed {bars['Speed']}, Strength {bars['Strength']}, Drift {bars['Drift']}")
    return out, {
        "source": "dsf",
        **({"game": "FH4", "host_speed_limit": rules is not None} if fh4 else {}),
        "host": host_id,
        "same_model": ctx.same_model,
        "changed": len(changes),
        "bars": bars,
        "feel_donors": donors,
        "changes": [[pid, old, val, rule] for pid, old, val, rule in changes],
    }


def _synth_non_handling(
    out: dict[int, float],
    ctx: Context,
    body_cands: list[dict],
    rows: list[dict],
) -> None:
    """Populate coherent non-handling visual/camera/mirror/wheel-kinematics/damage sets
    from the 5-neighbor catalog medoid (or catalog anchor on family hosts), overriding with
    confirmed-static Forza/vanilla derivations."""
    nh_pids = {p for grp in SYNTH_NON_HANDLING_SETS.values() for p in grp}
    nh_scales = {pid: _scale(rows, pid) for pid in nh_pids}
    use_anchor = ctx.family or len(body_cands) < 3
    for gpids in SYNTH_NON_HANDLING_SETS.values():
        donor = ctx.host if use_anchor else _medoid_of(body_cands, gpids, nh_scales)
        for pid in gpids:
            out[pid] = value(donor["params"], pid)
    if ctx.car.rear_solid_axle:
        out[591], out[592], out[593] = 0.0, -1.0, 0.0
    if value(ctx.host["params"], 604) != 0.0:
        out[604] = value(ctx.host["params"], 604)
    out[503] = H.ENGINE_FIRE_DAMAGE_THRESHOLD
    out[561] = H.CAMERA_HEAD_SPEED_CURVE
    out[595] = H.WHEEL_LATERAL_FLEX_SCALE


# Parameters kept explicit even when equal to FUN_0088AC20 defaults so post-handling
# settle_wheels always shifts CoG (p30/p599) and active camera Y mounts together.
_KEEP_EXPLICIT_PIDS = frozenset({30, 599, 301, 304, 536})


def _prune_defaults(params: dict[int, float]) -> dict[int, float]:
    """Drop dead IDs, unused gear slots above p282, and entries equal to FUN_0088AC20 defaults
    (keeping p30/p599 and active chase/bonnet Y mounts explicit for settle_wheels)."""
    out = dict(params)
    for pid in H.DEAD_PIDS:
        out.pop(pid, None)
    n_gears = max(1, int(value(out, 282)))
    for gpid in range(276 + n_gears, 282):
        out.pop(gpid, None)
    for pid in list(out):
        if pid not in _KEEP_EXPLICIT_PIDS and H.same_f32(out[pid], H.exe_default(pid)):
            out.pop(pid, None)
    return out


def _synth_same_model(
    anchor_params: dict[int, float],
    new_h: dict[int, float],
    ctx: Context,
    hub_y: float,
    axle_mid: float,
) -> dict[int, float]:
    """Re-anchor a same-model catalog VO3D to the target car's own wheel hubs."""
    out = dict(anchor_params)
    out.update(new_h)
    dy_hub = hub_y - ctx.host["hub_y"]
    dz_mid = axle_mid - ctx.host["axle_mid"]
    out[30] = value(out, 30) + dy_hub
    out[599] = vehicle_cameras.chase_pivot_y_for_cog(out[30])
    out[32] = value(out, 32) + dz_mid
    for pid in (452, 455):
        if pid in out:
            out[pid] = out[pid] + dy_hub
    if 453 in out:
        out[453] = out[453] - dz_mid
    return out


def _synth_from_catalog(
    ctx: Context,
    new_h: dict[int, float],
    body_cands: list[dict],
    rows: list[dict],
    *,
    hub_y: float,
    axle_mid: float,
    feel: str,
) -> dict[int, float]:
    """Assemble a fresh VO3D from FUN_0088AC20 defaults + catalog medoids + Forza geometry."""
    out: dict[int, float] = {}
    use_medoid = feel == "medoid" and not ctx.family
    for gpids in FEEL_GROUPS.values():
        donor = feel_donor(ctx, gpids) if use_medoid else ctx.host
        for pid in gpids:
            out[pid] = value(donor["params"], pid)
    dd = ctx.drive_donor or ctx.host
    for pid in DRIVE_GROUP:
        out[pid] = value(dd["params"], pid)
    for mpid in MISC_HANDLING_PIDS:
        out[mpid] = (
            statistics.median(value(n["params"], mpid) for n in ctx.neighbors)
            if use_medoid
            else value(ctx.host["params"], mpid)
        )
    for pid, val in new_h.items():
        if pid in NOT_HANDLING or (use_medoid and pid in MISC_HANDLING_PIDS):
            continue
        out[pid] = val
    # Re-anchor CoG directly to the car's own wheel hubs (not the catalog anchor's).
    fw = min(max(ctx.car.front_weight, H.FRONT_WEIGHT_CLAMP[0]), H.FRONT_WEIGHT_CLAMP[1])
    out[30] = hub_y + ctx.car.cm_height - ctx.car.drive_radius + COG_HEIGHT_OFFSET
    out[599] = vehicle_cameras.chase_pivot_y_for_cog(out[30])
    out[32] = axle_mid + (fw - 0.5) * ctx.car.wheelbase
    rock = H.engine_rock_angle(ctx.car)
    out[512] = rock if rock is not None else value(ctx.host["params"], 512)
    _synth_non_handling(out, ctx, body_cands, rows)
    return out


def synthesize_vo3d(
    media: str,
    dbs: list[Path],
    *,
    hub_y: float,
    axle_mid: float,
    forza_overlays: dict[int, float] | None = None,
    feel: str = "medoid",
    log=print,
    fh4: bool = False,
    fleet: dict[int, dict] | None = None,
    exclude: set[int] | None = None,
) -> tuple[dict[int, float], dict]:
    """Host-free VO3D synthesis: build a complete VO3D starting from FUN_0088AC20 defaults
    with zero dependency on any UPVH template host VO3D (issue #903).

    Uses the car's own wheel geometry (`hub_y`, `axle_mid`), Forza physics, optional
    already-computed Forza overlays (`p430..435`, `p535..537`, `p538`, `p559`, `p605`,
    `p596`), and the offline vanilla fleet catalog purely as a handling/visual reference
    database. Held-out validated over all 48 vanilla/Forza pairs: weighted MAD 0.5681 vs
    0.5938 host-dependent, handling_sim 60-100 0.1375 vs 0.1386 (research/handling.md, #903)."""
    fleet = load_fleet() if fleet is None else fleet
    car = H.load_forza(media, dbs)
    gamedbs = {"FH4": dbs[0]} if fh4 else None
    order, same = ranked_hosts(media, gamedbs=gamedbs)
    loo = os.environ.get("DSF_HANDLING_LOO") == "1"
    excl = (same if loo else set()) | set(exclude or ())
    order = [i for i in order if i in fleet and i not in excl]
    if not order:
        raise ValueError(f"{media}: no catalog reference hosts left after exclusions")
    anchor_id = order[0]
    same_model = anchor_id in same and not loo and not exclude
    ctx = context(
        anchor_id,
        media,
        fleet,
        order,
        exclude=excl,
        base=dict(fleet[anchor_id]["params"]),
        car=car,
        dbs=dbs,
        same_model=same_model,
        gamedbs=gamedbs,
    )
    rules = None
    if fh4 and car.top_speed_mph <= 0:
        rules = (SAME_MODEL_RULES if ctx.same_model else RULES) | {160: "H"}
        log("  handling: no positive TopSpeed-mph, keeping catalog p160")
    new_h, changes = build(ctx, rules=rules, feel=feel)
    rows = fit_set({k: v for k, v in fleet.items() if k not in excl})

    if ctx.same_model:
        out = _synth_same_model(fleet[anchor_id]["params"], new_h, ctx, hub_y, axle_mid)
    else:
        body_cands = [fleet[i] for i in order[:FEEL_DONOR_COUNT]]
        out = _synth_from_catalog(ctx, new_h, body_cands, rows, hub_y=hub_y, axle_mid=axle_mid, feel=feel)

    if forza_overlays:
        out.update(forza_overlays)
    if not ctx.same_model or (forza_overlays and 431 in forza_overlays):
        out.update(vehicle_cameras.cockpit_rear_vertical_from_head(out))
    out = _prune_defaults(out)

    donors = sorted({rule.split(" from ")[1] for _, _, _, rule in changes if " from " in rule})
    bars = stat_bars(out, ctx.specs)
    log(
        f"  handling (dsf synth): {len(out)} VO3D overrides from catalog ref {anchor_id}"
        + (" (same model)" if ctx.same_model else "")
        + (f", feel sets from {', '.join(donors)}" if donors else "")
        + f"; {car.mass:.0f} kg, {car.drive}, {ctx.specs.power:.0f} kW, {ctx.specs.torque:.0f} Nm"
    )
    return out, {
        "source": "dsf-synth",
        **({"game": "FH4", "host_speed_limit": rules is not None} if fh4 else {}),
        "catalog_ref": anchor_id,
        "same_model": ctx.same_model,
        "params": len(out),
        "bars": bars,
        "feel_donors": donors,
    }


def ranked_hosts(
    media: str, exclude_model_of: int | None = None, *, gamedbs: dict[str, Path] | None = None
) -> tuple[list[int], set[int]]:
    """Host IDs best first (host_select), and the IDs of the car's own vanilla model."""
    hosts = HS.survey()
    info = HS.forza_info(media, gamedbs=gamedbs)
    same = {h["id"] for h in hosts if HS.identity_score(h, info)[0] >= 60}
    if exclude_model_of is not None:
        same.add(exclude_model_of)
    order = [r.id for r in HS.rank(info, hosts) if not r.excluded]
    return order, same


# --- leave-one-out ----------------------------------------------------------------------

GEAR_METRICS = {
    1001: "gear1_mph_at_redline",
    1002: "gear2_mph_at_redline",
    1003: "top_gear_redline_over_p160",
    1004: "gear_count",
}


def gear_metrics(params: dict[int, float]) -> dict[int, float]:
    """What the gearing does: speed at redline in first and second gear, top gear at
    redline relative to the top speed limit, gear count."""
    n = max(1, int(value(params, 282)))
    unit = value(params, 361) * value(params, 360) * value(params, 42) * math.pi / 30 * 2.23694
    out = {
        1001: value(params, 276) * unit,
        1004: float(n),
        1003: value(params, 276 + n - 1) * unit / max(value(params, 160), 1.0),
    }
    out[1002] = value(params, 277) * unit if n > 1 else out[1001]
    return out


def _scale(rows: list[dict], pid: int) -> float:
    vals = sorted(value(r["params"], pid) for r in rows)
    med = statistics.median(vals)
    mad = statistics.median(abs(v - med) for v in vals) * 1.4826
    if mad <= 1e-9:
        mad = statistics.pstdev(vals)
    return mad if mad > 1e-9 else max(abs(med), 1.0)


def loo(
    rules_to_try: tuple[str, ...] = ("H", "M", "F", "A", "N", "Z", "R", "W"),
    csv_path: Path | None = None,
    verbose: bool = False,
) -> None:
    fleet = load_fleet()
    rows = fit_set(fleet)
    pids = sorted({pid for car in fleet.values() for pid in car["params"]} - NOT_HANDLING)
    pids = [p for p in pids if sum(1 for c in fleet.values() if p in c["params"]) >= 10 or p in H.PARAMS]
    scales = {pid: _scale(rows, pid) for pid in pids}
    gm = [gear_metrics(r["params"]) for r in rows]
    for k in GEAR_METRICS:
        vals = [g[k] for g in gm]
        med = statistics.median(vals)
        scales[k] = statistics.median(abs(v - med) for v in vals) * 1.4826 or statistics.pstdev(vals) or 1.0
    pids_and_metrics = pids + list(GEAR_METRICS)
    errors: dict[str, dict[int, list[float]]] = {}
    hosts_used = []
    per_car: dict[tuple, dict[str, list[float]]] = {}
    for sid, media in PAIRS.items():
        try:
            car = H.load_forza(media, default_dbs())
        except (SystemExit, ValueError, LookupError) as error:
            print(f"skip {media}: {error}", file=sys.stderr)
            continue
        order, same = ranked_hosts(media, sid)
        order = [i for i in order if i not in same]
        host_id = order[0]
        hosts_used.append((sid, media, host_id))
        ctx = context(host_id, media, fleet, order, exclude=same, car=car)
        truth = fleet[sid]["params"]
        z = forza_values(ctx)
        variants: dict[str, dict[int, float]] = {}
        # Per-parameter candidates, evaluated with the mass from rule Z (Forza mass) first.
        new0 = {0: z.get(0, value(ctx.base, 0)), 18: torque_power_rule(car)}
        for pid in pids:
            if pid in GEAR_PIDS or pid in (32, 371, 392):
                continue
            c = candidates(ctx, pid, new0)
            if pid in z:
                c["Z"] = z[pid]
            for rule, val in c.items():
                variants.setdefault(rule, {})[pid] = val
        # Joint rules.
        built, _ = build(ctx)
        full_dsf = dict(ctx.base)
        full_dsf.update(built)
        built, _ = build(ctx, feel="medoid")
        full_med = dict(ctx.base)
        full_med.update(built)
        built, _ = build(ctx, feel="medoid", drive_set=False)
        full_nod = dict(ctx.base)
        full_nod.update(built)
        full_forza = dict(ctx.base)
        full_forza.update(z)
        full_host = dict(ctx.base)
        for name, params in (
            ("dsf", full_dsf),
            ("medoid", full_med),
            ("nodrive", full_nod),
            ("forza", full_forza),
            ("host", full_host),
        ):
            variants[name] = {pid: value(params, pid) for pid in pids}
            variants[name][32] = value(params, 32) - ctx.host["axle_mid"] + fleet[sid]["axle_mid"]
        for rule in ("GH", "GZ", "GX"):
            p160 = full_dsf.get(160, value(ctx.base, 160))
            g = gear_rule(
                ctx, rule, p160, full_dsf.get(42, value(ctx.base, 42)), full_dsf.get(360, value(ctx.base, 360)), z
            )
            merged = dict(ctx.base)
            merged.update({k: full_dsf[k] for k in (42, 160, 360) if k in full_dsf})
            merged.update(g)
            variants[rule] = {pid: value(merged, pid) for pid in GEAR_PIDS}
            variants[rule].update(gear_metrics(merged))
        for name, params in (
            ("dsf", full_dsf),
            ("medoid", full_med),
            ("nodrive", full_nod),
            ("forza", full_forza),
            ("host", full_host),
        ):
            variants[name].update(gear_metrics(params))
        truth = dict(truth)
        truth_metrics = gear_metrics(truth)
        variants["CY"] = {30: car.cm_height - car.drive_radius + COG_HEIGHT_OFFSET + fleet[sid]["hub_y"]}
        for name in ("dsf", "medoid", "nodrive"):
            if name in variants and 30 in variants[name]:
                variants[name][30] += fleet[sid]["hub_y"] - ctx.host["hub_y"]
        for rule, _rel in (("CH", None), ("CZ", None)):
            hw = value(ctx.base, 392) or ctx.host["wheelbase"]
            if rule == "CH":
                off = (value(ctx.base, 32) - ctx.host["axle_mid"]) * car.wheelbase / hw
            else:
                off = z.get(32, value(ctx.base, 32)) - ctx.host["axle_mid"]
            variants[rule] = {32: off + fleet[sid]["axle_mid"]}
        for name, params in variants.items():
            for pid, val in params.items():
                if pid not in scales:
                    continue
                actual = truth_metrics[pid] if pid in truth_metrics else value(truth, pid)
                err = abs(val - actual) / scales[pid]
                errors.setdefault(name, {}).setdefault(pid, []).append(min(err, 10.0))
                if name in ("medoid", "forza", "host"):
                    w = WEIGHT.get(pid, 1.0 if pid in GEAR_METRICS else MISC_WEIGHT)
                    acc = per_car.setdefault((sid, media, host_id), {}).setdefault(name, [0.0, 0.0])
                    acc[0] += w * min(err, 10.0)
                    acc[1] += w
        if verbose:
            print(f"{sid} {media}: host {host_id} ({fleet[host_id]['model']})", file=sys.stderr)

    def mean(name, pid):
        e = errors.get(name, {}).get(pid)
        return statistics.mean(e) if e else None

    print(f"# leave-one-out over {len(hosts_used)} pairs; error = |value - Reflections'| / fleet MAD")
    print(
        "pid\tname\tweight\t"
        + "\t".join(rules_to_try + ("GH", "GZ", "GX", "CH", "CZ", "CY"))
        + "\tbest\tdsf\tforza\thost\tmedoid"
    )
    totals = {
        "dsf": [0.0, 0.0],
        "medoid": [0.0, 0.0],
        "nodrive": [0.0, 0.0],
        "forza": [0.0, 0.0],
        "host": [0.0, 0.0],
        "best": [0.0, 0.0],
    }
    lines = []
    for pid in pids_and_metrics:
        w = WEIGHT.get(pid, 1.0 if pid in GEAR_METRICS else MISC_WEIGHT)
        cells = [mean(r, pid) for r in rules_to_try + ("GH", "GZ", "GX", "CH", "CZ", "CY")]
        named = {r: c for r, c in zip(rules_to_try + ("GH", "GZ", "GX", "CH", "CZ", "CY"), cells) if c is not None}
        if not named:
            continue
        best = min(named, key=named.get)
        d, f, h, md = mean("dsf", pid), mean("forza", pid), mean("host", pid), mean("medoid", pid)
        nd = mean("nodrive", pid)
        for name, val in (
            ("dsf", d),
            ("medoid", md),
            ("nodrive", nd),
            ("forza", f),
            ("host", h),
            ("best", named[best]),
        ):
            if val is not None:
                totals[name][0] += w * val
                totals[name][1] += w
        line = (
            f"{pid}\t{GEAR_METRICS.get(pid) or H.name(pid)}\t{w}\t"
            + "\t".join("-" if c is None else f"{c:.2f}" for c in cells)
            + f"\t{best}\t{'-' if d is None else f'{d:.2f}'}\t{'-' if f is None else f'{f:.2f}'}\t{'-' if h is None else f'{h:.2f}'}\t{'-' if md is None else f'{md:.2f}'}"
        )
        lines.append(line)
        print(line)
    print("# weighted mean error: " + ", ".join(f"{k} {v[0] / v[1]:.3f}" for k, v in totals.items() if v[1]))
    for group, (gpids, _) in GROUPS.items():
        parts = []
        for name in ("dsf", "medoid", "nodrive", "forza", "host"):
            vals = [mean(name, p) for p in gpids if mean(name, p) is not None]
            if vals:
                parts.append(f"{name} {statistics.mean(vals):.3f}")
        print(f"#   {group}: " + ", ".join(parts))
    print("# hosts: " + ", ".join(f"{sid}->{h}" for sid, _, h in hosts_used))
    print("# per car (weighted mean error): id media host medoid forza host")
    for (sid, media, host_id), acc in per_car.items():
        print(
            "#   "
            + "	".join(
                [str(sid), media, str(host_id)] + [f"{acc[k][0] / acc[k][1]:.3f}" for k in ("medoid", "forza", "host")]
            )
        )
    for k in ("medoid", "forza", "host"):
        vals = sorted(acc[k][0] / acc[k][1] for acc in per_car.values())
        print(
            f"# {k}: median {statistics.median(vals):.3f}, worst {vals[-1]:.3f}, "
            f"better than forza on {sum(1 for a in per_car.values() if a[k][0] / a[k][1] < a['forza'][0] / a['forza'][1] - 1e-9)}"
        )
    if csv_path:
        csv_path.write_text("\n".join(lines))


def gear_check() -> None:
    """Reflections' gearing against DSF's display function, over the vanilla/Forza pairs:
    per gear, the vanilla car's speed at the redline over the Forza gear's (same tyre and
    redline), and world_speed(v) / v for that Forza speed (research/handling.md, "Speed
    shown and world speed")."""
    fleet = load_fleet()
    for sid, media in PAIRS.items():
        try:
            car = H.load_forza(media, default_dbs())
        except (SystemExit, ValueError, LookupError):
            continue
        p = fleet[sid]["params"]
        red, radius = value(p, 42), value(p, 360)
        cells = []
        for i in range(min(int(value(p, 282)), len(car.gears))):
            dsf = value(p, 276 + i) * value(p, 361) * radius * red * math.pi / 30
            forza = red * math.pi / 30 * radius / (car.gears[i] * car.final_drive)
            cells.append(f"{dsf / forza:.2f}/{H.world_speed(forza) / forza:.2f}")
        print(f"{sid}	{media}	" + " ".join(cells))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("loo", help="leave-one-out over the 48 vanilla/Forza pairs")
    p.add_argument("--csv", type=Path)
    p.add_argument("-v", "--verbose", action="store_true")
    p = sub.add_parser("build", help="print the DSF-first VO3D changes for a Forza car")
    p.add_argument("--car", required=True)
    p.add_argument("--host", type=int, help="default: host_select's choice")
    p.add_argument("--exclude-self", action="store_true", help="skip hosts of the car's own vanilla model")
    p.add_argument("--feel", choices=("medoid", "host"), default="medoid")
    p = sub.add_parser("synth", help="synthesize a host-free VO3D from FUN_0088AC20 defaults")
    p.add_argument("--car", required=True)
    p.add_argument("--hub-y", type=float, default=-0.35, help="car wheel hub Y in DSF model space (m)")
    p.add_argument("--axle-mid", type=float, default=0.0, help="car axle midpoint Z in DSF model space (m)")
    p.add_argument("--exclude-self", action="store_true", help="skip hosts of the car's own vanilla model")
    p.add_argument("--feel", choices=("medoid", "host"), default="medoid")
    sub.add_parser("refresh", help="rebuild the fleet cache")
    sub.add_parser("gears", help="vanilla gearing vs DSF's display function over the pairs")
    args = parser.parse_args(argv)
    if args.cmd == "loo":
        loo(csv_path=args.csv, verbose=args.verbose)
    elif args.cmd == "gears":
        gear_check()
    elif args.cmd == "refresh":
        print(len(load_fleet(refresh=True)), "vehicles")
    elif args.cmd == "synth":
        fleet = load_fleet()
        _, same = ranked_hosts(args.car)
        params, rep = synthesize_vo3d(
            args.car,
            default_dbs(),
            hub_y=args.hub_y,
            axle_mid=args.axle_mid,
            feel=args.feel,
            fleet=fleet,
            exclude=same if args.exclude_self else None,
            log=lambda msg: print(f"# {msg}"),
        )
        print(f"# {args.car}: {rep['params']} params (catalog ref {rep['catalog_ref']}); bars {rep['bars']}")
        for pid in sorted(params):
            print(f"{pid}\t{H.name(pid)}\t{H.fmt(params[pid])}\t(def {H.fmt(H.exe_default(pid))})")
    else:
        fleet = load_fleet()
        order, same = ranked_hosts(args.car)
        if args.exclude_self:
            order = [i for i in order if i not in same]
        host = args.host or order[0]
        ctx = context(
            host,
            args.car,
            fleet,
            [host] + [i for i in order if i != host],
            exclude=same if args.exclude_self else set(),
            same_model=host in same,
        )
        _, changes = build(ctx, feel=args.feel)
        print(f"# {args.car} on {host} ({fleet[host]['model']}); specs {ctx.specs}")
        for pid, old, new, rule in changes:
            print(f"{pid}\t{H.name(pid)}\t{H.fmt(old)}\t{H.fmt(new)}\t{rule}")


if __name__ == "__main__":
    sys.exit(main())
