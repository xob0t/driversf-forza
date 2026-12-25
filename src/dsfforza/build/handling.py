"""Driver: San Francisco handling (VO3D): dump it, and generate it from Forza data.

VO3D is the sparse handling override list in each vehicle's full entry
(VEHC N, NONR/VO3D):

    u16 spool_id, u16 0, "VO3D", u32 version=1, u32 count,
    count x {u16 param_id, u16 0xAAAA, f32 value}

Driver.exe copies a static default for each of its 607 parameters into the
vehicle specification, then writes each listed value over it
(FUN_0088BD60: spec + 0x2C70 + 4 * id). research/handling.md lists what the
parameters mean and how that was established.

    uv run dsff handling dump <archive> --id 266 [--all]
    uv run dsff handling build <archive> --id 304 --car NIS_370Z_10 \\
        --db out/db/fh1_gamedb.slt --db out/db/fm4_gamedb.slt [--lua <vehiclestats.lua>] [--out vo3d.bin]
    uv run dsff handling apply <archive> <out.sp> --id 304 --car NIS_370Z_10 --db ... [--lua ...]

`build` starts from the host's VO3D (the vehicle at --id, normally a clone
made by clone_vehicle.py) and only changes parameters it can derive from the
Forza car. Everything else, including tyre grip, steering assists, cameras and
AI tuning, stays the host's. See MAPPING below and research/handling.md.
"""

from __future__ import annotations

import argparse
import math
import sqlite3
import statistics
import sys
from dataclasses import dataclass, field
from pathlib import Path

from dsfforza.formats.chnk import Entry, read_chunk, write_chunk
from dsfforza.formats.vehicle_mesh import child, payload
from dsfforza.formats.vehicles import find, parse_sslp
from dsfforza.formats.vo3d import (  # noqa: F401 - re-exported for callers/tests
    BOOL_PIDS,
    CAMERA_DEFAULTS,
    CAMERA_HEAD_SPEED_CURVE,
    CAMERA_VECTORS,
    DEAD_PIDS,
    DONOR_QUIRK_PIDS,
    ENGINE_FIRE_DAMAGE_THRESHOLD,
    EXE_DEFAULTS,
    FILL,
    HEADER,
    PARAM_COUNT,
    PARAMS,
    RECORD,
    VO3D,
    WHEEL_LATERAL_FLEX_SCALE,
    Param,
    exe_default,
    name,
    patch_vo3d,
    same_f32,
)

NONR_LIMIT = 0x6D000  # per-slot NONR buffer for kind-0 entries (SSLP +0x08, spool-limits.md)


# --- host vehicle ----------------------------------------------------------------------


@dataclass
class Host:
    spool_id: int
    vo3d: VO3D
    wheelbase: float
    track: float
    hub_y: float
    axle_mid: float
    stats: dict[str, str] = field(default_factory=dict)  # Lua vehicleStats entry, if given


def full_nonr(stream, root: list[Entry], spool_id: int) -> Entry:
    """NONR of the vehicle's full entry."""
    ssic = find(root, "SSIC")
    records = parse_sslp(payload(stream, find(find(ssic.children, "NONR").children, "SSLP")))
    index = {sid: idx for sid, idx, _ in records}
    if spool_id not in index:
        raise SystemExit(f"spool ID {spool_id} is not in the archive")
    return child(root[index[spool_id]], "NONR")


def host_entries(stream, root: list[Entry], spool_id: int) -> tuple[Entry, Entry]:
    """(NONR/VO3D, NONR/UPVH) entries of the vehicle's full entry."""
    nonr = full_nonr(stream, root, spool_id)
    return child(nonr, "VO3D"), child(nonr, "UPVH")


def hub_geometry(upvh_data: bytes) -> tuple[float, float, float, float]:
    """(wheelbase, track, hub_y, axle_mid) from the UPVH wheel table."""
    from dsfforza.formats import upvh

    wheels = [w[:3] for w in upvh.parse(upvh_data).vec4s("wheels")]
    zs = [w[2] for w in wheels]
    return (
        max(zs) - min(zs),
        2 * statistics.mean(abs(w[0]) for w in wheels),
        statistics.mean(w[1] for w in wheels),
        (max(zs) + min(zs)) / 2,
    )


def lua_stats(path: Path | None) -> dict[int, dict[str, str]]:
    """vehicleStats from the game's vehiclestats.lua: {id: {key: value}} (game_data.read_vehiclestats)."""
    if path is None:
        return {}
    from dsfforza.game import game_data

    return game_data.read_vehiclestats(path)


def load_host(archive: Path, spool_id: int, lua: Path | None = None) -> Host:
    with archive.open("rb") as stream:
        root = read_chunk(stream, 0).entries
        vo3d_entry, upvh_entry = host_entries(stream, root, spool_id)
        vo3d = VO3D.parse(payload(stream, vo3d_entry))
        geometry = hub_geometry(payload(stream, upvh_entry))
    stats = lua_stats(lua)
    # A clone keeps its source's stats only if the Lua file has an entry for the new ID.
    return Host(spool_id, vo3d, *geometry, stats=stats.get(spool_id, {}))


# --- Forza car -------------------------------------------------------------------------

DRIVE_TYPES = {1: "FWD", 2: "RWD", 3: "AWD"}


@dataclass
class ForzaCar:
    media: str
    source: str  # database path
    mass: float  # kg
    front_weight: float  # 0..1
    cm_height: float  # m, from the ground
    block: tuple[float, float, float]  # inertia box: width, height, length (m)
    wheelbase: float
    track_front: float  # outer, m
    track_rear: float
    bbox_min: tuple[float, float, float]
    bbox_max: tuple[float, float, float]
    tyre_radius_front: float
    tyre_radius_rear: float
    drive: str  # FWD / RWD / AWD
    rear_split: float  # AWD rear torque share
    final_drive: float
    gears: list[float]  # forward ratios
    reverse: float
    shift_time: float
    redline: float  # rpm
    stall: float
    curve_rpm: list[float]
    curve_nm: list[float]
    top_speed_mph: float
    steer_max_angle: float
    drag: float
    spring_front: float
    spring_rear: float
    # Data_Drivetrain.EngineMountingDirection: 0 unspecified, 1 longitudinal, 2 transverse.
    engine_mounting: int = 0
    # List_SpringDamperPhysics: SuspensionPhysicsTypeID == 1 (SOLID) or
    # CamberChangeRatioCompression == 0.0 on stock rear axle (0 false positives across 855
    # FH1+FM4 rows; catches 5 solid-axle cars where Turn 10 left TypeID=0 with zero bump camber).
    rear_solid_axle: bool = False

    @property
    def peak_torque(self) -> tuple[float, float]:
        """(Nm, rpm) at the curve's maximum up to the redline."""
        pairs = [(t, r) for r, t in zip(self.curve_rpm, self.curve_nm) if r <= self.redline]
        return max(pairs)

    @property
    def peak_power(self) -> tuple[float, float]:
        """(kW, rpm)."""
        return max((t * r * math.pi / 30 / 1000, r) for r, t in zip(self.curve_rpm, self.curve_nm) if r <= self.redline)

    def torque_at(self, rpm: float) -> float:
        rpms, nms = self.curve_rpm, self.curve_nm
        if rpm <= rpms[0]:
            return nms[0]
        for (r0, t0), (r1, t1) in zip(zip(rpms, nms), zip(rpms[1:], nms[1:])):
            if r0 <= rpm <= r1:
                return t0 + (t1 - t0) * (rpm - r0) / (r1 - r0)
        return nms[-1]

    @property
    def drive_radius(self) -> float:
        if self.drive == "FWD":
            return self.tyre_radius_front
        if self.drive == "RWD":
            return self.tyre_radius_rear
        return self.rear_split * self.tyre_radius_rear + (1 - self.rear_split) * self.tyre_radius_front


def _tyre_radius(width_mm: float, aspect: float, rim_in: float) -> float:
    return rim_in * 0.0254 / 2 + width_mm * aspect / 100 / 1000


def load_forza(media: str, databases: list[Path]) -> ForzaCar:
    """Read a car's vanilla physics from the first FH1, FM4 or FH4 database that has it."""
    for db in databases:
        con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            con.row_factory = sqlite3.Row
            car = con.execute("SELECT * FROM Data_Car WHERE MediaName = ? COLLATE NOCASE", (media,)).fetchone()
            if car is not None:
                return _read_car(con, car, db)
        finally:
            con.close()
    raise SystemExit(f"{media}: not in {', '.join(map(str, databases))}")


def _one(con, sql: str, *args) -> sqlite3.Row:
    row = con.execute(sql, args).fetchone()
    if row is None:
        raise ValueError(f"no row: {sql} {args}")
    return row


def _stock_power_unit(con, cid):
    engine = con.execute("SELECT EngineID FROM List_UpgradeEngine WHERE Ordinal = ? AND IsStock = 1", (cid,)).fetchone()
    if engine is not None:
        return _one(con, "SELECT * FROM List_UpgradeEngineCamshaft WHERE EngineID = ? AND IsStock = 1", engine[0])
    from dsfforza.formats import fh4_db

    if not fh4_db.has_powertrain(con):
        raise ValueError(f"no stock engine for ordinal {cid}")
    motors = con.execute(
        """SELECT m.*, t.NumTorqueValues FROM List_UpgradeMotor u
        JOIN Data_Motor m ON m.MotorID=u.MotorID
        JOIN List_TorqueCurve t ON t.TorqueCurveID=m.TorqueCurveFullThrottleID
        WHERE u.Ordinal=? AND u.IsStock=1""",
        (cid,),
    ).fetchall()
    if len(motors) != 1:
        raise ValueError(f"no unique stock motor and torque curve for ordinal {cid}")
    motor = motors[0]
    count = motor["NumRPMEntriesArray"]
    if not isinstance(count, int) or count < 2 or count != motor["NumTorqueValues"]:
        raise ValueError(f"invalid stock motor sample count for ordinal {cid}")
    # FH4 electric motors deliver torque from zero shaft speed, without
    # a combustion stall. 100 RPM per sample independently reproduces the
    # four SimPeakPower values at SimPeakAngVel (research/fh4-handling.md).
    return dict(motor) | {"StallRPM": 0.0, "TorqueCurveMaxRPM": 100 * (count - 1)}


def _read_car(con, car: sqlite3.Row, db: Path) -> ForzaCar:
    cid = car["Id"]
    body_id = _one(con, "SELECT CarBodyID FROM List_UpgradeCarBody WHERE Ordinal = ? AND IsStock = 1", cid)[0]
    body = _one(con, "SELECT * FROM Data_CarBody WHERE Id = ?", body_id)
    weight = con.execute(
        "SELECT * FROM List_UpgradeCarBodyWeight WHERE CarBodyId = ? AND IsStock = 1", (body_id,)
    ).fetchone()
    drivetrain_id = _one(con, "SELECT DrivetrainID FROM List_UpgradeDrivetrain WHERE Ordinal = ? AND IsStock = 1", cid)[
        0
    ]
    drivetrain = _one(con, "SELECT * FROM Data_Drivetrain WHERE DrivetrainID = ?", drivetrain_id)
    drive = DRIVE_TYPES[drivetrain["DrivetypeID"]]
    engine_mounting = (
        int(drivetrain["EngineMountingDirection"] or 0) if "EngineMountingDirection" in set(drivetrain.keys()) else 0
    )
    gearbox = _one(
        con, "SELECT * FROM List_UpgradeDrivetrainTransmission WHERE DrivetrainID = ? AND IsStock = 1", drivetrain_id
    )
    ratios = [gearbox[f"GearRatio{i}"] for i in range(gearbox["NumGears"])]
    diff = con.execute(
        "SELECT * FROM List_UpgradeDrivetrainDifferential WHERE DrivetrainID = ? AND IsStock = 1", (drivetrain_id,)
    ).fetchone()
    cam = _stock_power_unit(con, cid)
    curve = _one(con, "SELECT * FROM List_TorqueCurve WHERE TorqueCurveID = ?", cam["TorqueCurveFullThrottleID"])
    count = curve["NumTorqueValues"]
    step = cam["TorqueCurveMaxRPM"] / (count - 1)
    rpms = [i * step for i in range(count)]
    nms = [curve[f"v{i}"] * curve["TorqueScale"] for i in range(count)]
    # The last sample is often a large negative value past the curve's end; drop
    # everything after the peak from the first non-positive sample on.
    peak_index = max(range(count), key=nms.__getitem__)
    end = next((i for i in range(peak_index, count) if nms[i] <= 0), count)
    rpms, nms = rpms[:end], nms[:end]
    # Vanilla upgrade parts (turbos, intake, ...) rescale the curve. Rather than model
    # each, scale it so its peak matches the game's own simulated peak torque.
    sim_peak = car["SimPeakTorque"] * 100
    curve_peak = max(t for r, t in zip(rpms, nms) if r <= cam["RedlineRPM"])
    if sim_peak > 0 and curve_peak > 0:
        nms = [t * sim_peak / curve_peak for t in nms]
    springs = con.execute(
        "SELECT FrontSpringDamperPhysicsID, RearSpringDamperPhysicsID FROM List_UpgradeSpringDamper"
        " WHERE Ordinal = ? AND IsStock = 1",
        (cid,),
    ).fetchone()
    rates = []
    rear_solid_axle = False
    for idx, spring_id in enumerate(springs or (None, None)):
        row = con.execute(
            "SELECT * FROM List_SpringDamperPhysics WHERE SpringDamperPhysicsID = ?", (spring_id,)
        ).fetchone()
        rates.append(row["DefSpringRate"] if row else 0.0)
        if idx == 1 and row:
            cols = set(row.keys())
            is_solid = ("SuspensionPhysicsTypeID" in cols and row["SuspensionPhysicsTypeID"] == 1) or (
                "CamberChangeRatioCompression" in cols and row["CamberChangeRatioCompression"] == 0.0
            )
            rear_solid_axle = bool(is_solid)
    return ForzaCar(
        media=car["MediaName"],
        source=str(db),
        mass=weight["Mass"] if weight else car["CurbWeight"] * 100,
        front_weight=weight["CMBackFront"] if weight else car["WeightDistribution"],
        cm_height=weight["CMHeight"] if weight else 0.5,
        block=(weight["BlockDimX"], weight["BlockDimY"], weight["BlockDimZ"]) if weight else (0, 0, 0),
        wheelbase=body["ModelWheelbase"],
        track_front=body["ModelFrontTrackOuter"],
        track_rear=body["ModelRearTrackOuter"],
        bbox_min=(body["PristineBoundingBoxMinX"], body["PristineBoundingBoxMinY"], body["PristineBoundingBoxMinZ"]),
        bbox_max=(body["PristineBoundingBoxMaxX"], body["PristineBoundingBoxMaxY"], body["PristineBoundingBoxMaxZ"]),
        tyre_radius_front=_tyre_radius(car["FrontTireWidthMM"], car["FrontTireAspect"], car["FrontWheelDiameterIN"]),
        tyre_radius_rear=_tyre_radius(car["RearTireWidthMM"], car["RearTireAspect"], car["RearWheelDiameterIN"]),
        drive=drive,
        rear_split=diff["RearToqueSplit"] if diff else 0.5,
        final_drive=gearbox["FinalDriveRatio"],
        gears=[r for r in ratios[1:] if r > 0],
        reverse=ratios[0] if ratios and ratios[0] < 0 else -3.5,
        shift_time=gearbox["GearShiftTime"],
        redline=cam["RedlineRPM"],
        stall=cam["StallRPM"],
        curve_rpm=rpms,
        curve_nm=nms,
        top_speed_mph=car["TopSpeed-mph"],
        steer_max_angle=car["SteerMaxAngle"],
        drag=car["BodyAeroLongitudinalDrag"] * (car["GameDragScale"] or 1.0),
        spring_front=rates[0],
        spring_rear=rates[1],
        engine_mounting=engine_mounting,
        rear_solid_axle=rear_solid_axle,
    )


# --- mapping ---------------------------------------------------------------------------
# Fits from the 45 vanilla DSF vehicles that have a Forza counterpart (research/handling.md):
#   p160 ~ 50.83 + 0.477 * Forza TopSpeed-mph  (residual sd 8.3 mph; DSF caps at 160)
#   p18  ~ exp(3.2354) * peak_Nm^0.1211 * peak_kW^0.4497 (held out below, TORQUE_POWER_FIT)
#   inertia ~ k * box inertia from Forza's BlockDim (k = 2.30, 2.36, 2.70; held out below)
#   torque at idle / redline ~ 0.92 / 0.87 x Forza's value
# and the fleet's 5-95% ranges, used as clamps.
TOP_SPEED_FIT = (50.83, 0.477)  # forza mode only; the DSF-first p160 is dsf_top_speed (#462)
TOP_SPEED_CAP = 160.0
# p18 from peak torque and power (Forza curve, Nm and kW): fitted on the pre-#688 45 pairs
# (Volt, F-350 and Q7 left out; refitting the current 45 pairs after #688's Challenger and
# Jaguar fixes gives 3.2699, 0.1023, 0.4639). Shared by --handling dsf (rule TP) and
# --handling forza (replaces the retired torque-only TORQUE_FIT, which failed held-out
# validation against TP and lost to the host on handling_sim 60-100 win/loss). Handling
# values are an authored domain (AGENTS.md). Held out (research/handling.md, "Held-out
# validation of the handling fits", #516): refitted without each pair's model over all 48
# pairs / 47 multi-gear pairs (p282 > 1) / 45 pairs, |log error| median 0.0758 / 0.0727 /
# 0.0633 (mean 0.1370 / 0.1183 / 0.1193, MAD 0.709 / 0.642 / 0.652, nearer than host on
# 32 / 33 / 34 of 48; shipped in-sample 0.0570 / 0.1147 / 0.633), against 0.0835 / 0.1683 /
# 0.888 for the host, 0.0980 / 0.1546 / 0.835 for fleet prediction A, 0.6044 / 2.357 for
# Forza-derived torque, and 0.1018 / 0.980 for pace; on the zero-leakage nested handling_sim
# base, 60-100 mean 0.168 / 0.165 / 0.170 (matched 0.145 / 0.165 / 0.162 vs 0.192 host) and
# v20 5.2 / 6.0 / 5.7 mph vs 6.3 for the host.
TORQUE_POWER_FIT = (3.2354, 0.1211, 0.4497)


def torque_power_rule(car: ForzaCar) -> float:
    a, b, c = TORQUE_POWER_FIT
    return math.exp(a + b * math.log(car.peak_torque[0]) + c * math.log(car.peak_power[0]))


# Inertia p15..p17 = k x the box inertia of Forza's BlockDim and mass: k the median ratio of
# Reflections' values to the box over the 48 vanilla/Forza pairs (an authored domain,
# AGENTS.md). Held out (research/handling.md, "Held-out validation of the handling fits",
# #518): refitted without each pair's model, k moves 2.294..2.302 / 2.359..2.363 /
# 2.698..2.700, and the held-out |log error| has median 0.060 / 0.043 / 0.095 against
# 0.18 / 0.18 / 0.13 for the host's values, 0.11 / 0.10 / 0.10 for host x mass and
# 0.83 / 0.86 / 0.99 for Forza's plain box (k = 1); nearer than the host on 37 / 39 / 30.
INERTIA_K = (2.30, 2.36, 2.70)
CURVE_SCALE = (0.92, 0.87)
CLAMP = {522: (0.5, 0.87), 523: (0.53, 0.78), 524: (0.38, 0.75), 371: (0.15, 0.3)}
# Forza's front weight clamped to the vanilla fleet's 5..95% range (137 cars: 0.420..0.575):
# rule CZ (p32) and rule W (p345, p505). Held out (research/handling.md, "Held-out
# validation of the handling fits", #519): on the 14 of 48 pairs where 0.42..0.58 binds,
# the shipped clamp is nearer Reflections' on 13 / 11 / 12 (p345 / p505 / p32), mean |error|
# 0.028 / 0.127 / 0.084 against 0.045 / 0.181 / 0.141 unclamped (fold 5..95% binds on 19
# pairs: nearer on 16 / 13 / 16, mean |error| 0.025 / 0.109 / 0.076 vs 0.040 / 0.156 / 0.122).
FRONT_WEIGHT_CLAMP = (0.42, 0.58)
# Scaled by the mass ratio (new / host): the vanilla fleet keeps these roughly
# proportional to mass (p368 = 0.65 x mass, IQR 11%), so scaling keeps the host's
# ride frequency, grip in g, and drivetrain-to-body inertia ratio.
MASS_SCALED = (1, 2, 13, 355, 356, 357, 358, 359, 367, 368, 369)
MAX_GEARS = 6


MPH = 2.23694  # m/s -> mph (FUN_006C5A80: 0x00E18804 = 2.23694)

# FUN_008994F0: the speed the player is shown for a world speed v (m/s). The HUD readout
# (FUN_006C5A80: x 2.237 mph or x 3.6 km/h), the cockpit speedometer (FUN_00891670) and
# Lua's displayedTopSpeed go through it: v up to 22 m/s as it is, above that
# v x (1 + ((v - 22) x 0.00995) ^ 1.7), at most v x 1.3 (from 71.5 m/s, 160 mph, on).
DISPLAY_KNEE = 22.0  # 0x00DD9630
DISPLAY_RATE = 0.00995  # 0x00E39F38
DISPLAY_POWER = 1.7  # 0x00E2E110
DISPLAY_MAX = 1.3  # 0x00DD6A28


def displayed_speed(v: float) -> float:
    """FUN_008994F0: the shown speed for world speed v (m/s), both m/s."""
    if v <= DISPLAY_KNEE:
        return v
    return v * min(1 + ((v - DISPLAY_KNEE) * DISPLAY_RATE) ** DISPLAY_POWER, DISPLAY_MAX)


def world_speed(shown: float) -> float:
    """The world speed (m/s) DSF shows as `shown` (m/s): the inverse of displayed_speed,
    which rises monotonically."""
    if shown <= DISPLAY_KNEE:
        return shown
    if shown >= displayed_speed(DISPLAY_KNEE + (DISPLAY_MAX - 1) ** (1 / DISPLAY_POWER) / DISPLAY_RATE):
        return shown / DISPLAY_MAX
    lo, hi = DISPLAY_KNEE, shown
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if displayed_speed(mid) < shown else (lo, mid)
    return (lo + hi) / 2


def dsf_top_speed(car: ForzaCar) -> float:
    """p160 (mph of world speed; FUN_008BC4D0 governs at p160 x 0.447 m/s): the world
    speed DSF shows as Forza's top speed, Data_Car TopSpeed-mph."""
    return world_speed(car.top_speed_mph / MPH) * MPH


def engine_rock_angle(car: ForzaCar) -> float | None:
    """p512 (rad; FUN_008BEE70 applies engine torque reaction along (sin p512, 0, -cos p512)
    whenever at least one wheel is grounded): derived from Data_Drivetrain.EngineMountingDirection.
    1 = longitudinal -> 0.0 (roll about Z), 2 = transverse -> -pi/2 (pitch about X),
    0 = unspecified in Forza gamedb -> None (keep host). Matches 48/48 vanilla/Forza pairs."""
    if car.engine_mounting == 2:
        return -math.pi / 2
    if car.engine_mounting == 1:
        return 0.0
    return None


def dsf_gearbox(car: ForzaCar) -> tuple[list[float], float, float]:
    """Forza's gearbox in DSF's form: (relative forward ratios, reverse, p361).

    DSF's speed in gear i is rel_i x p361 x p360 x rpm x pi/30 (FUN_008C28A0); p361 = 1 /
    (final drive x ref), ref the Forza gear nearest 1:1 (Reflections' convention). A world
    speed is shown as displayed_speed() of it, so a gear whose speed at the redline is v_i
    in Forza runs to world_speed(v_i) in DSF: rel_i = ref / gear_i x world_speed(v_i) / v_i.
    Reflections' gearboxes are built this way: the 8C, CTS-V, Viper ACR, Taurus SHO, Miura
    and GT-R match it gear by gear within 0.02 but for the Viper's sixth (research/handling.md, "Speed shown and world
    speed"). FUN_008C2420 copies six forward gears (p276..p281, p282 the count): a car with
    more keeps its first five and its top gear, so the launch gearing and the top speed are
    Forza's and only intermediate ratios are dropped (27 roster cars, the 7- and 8-speed
    boxes)."""
    gears = car.gears if len(car.gears) <= MAX_GEARS else car.gears[: MAX_GEARS - 1] + car.gears[-1:]
    reference = min(car.gears, key=lambda g: abs(g - 1.0))

    def scale(gear: float) -> float:
        v = car.redline * math.pi / 30 * car.drive_radius / (abs(gear) * car.final_drive)
        return world_speed(v) / v

    rels = [reference / g * scale(g) for g in gears]
    # Reverse: DSF forces p275 negative (a positive value becomes -0.25 x).
    return rels, -reference / abs(car.reverse) * scale(car.reverse), 1 / (car.final_drive * reference)


@dataclass
class Change:
    pid: int
    old: float | None  # host value, None if the host VO3D doesn't list it
    new: float
    rule: str


def _clamp(value: float, bounds: tuple[float, float]) -> float:
    return min(max(value, bounds[0]), bounds[1])


def gear_set(car: ForzaCar, top_speed_mph: float) -> tuple[list[float], float, float, float]:
    """(relative forward ratios, reverse, p361, p160) for DSF's gearbox.

    DSF speed in gear i: rel_i * p361 * p360 * rpm * pi / 30. p361 = 1 / (final
    drive * reference gear), the reference being the Forza gear closest to 1:1,
    as in the vanilla data. Vanilla vehicles reach p160 in top gear at redline
    (fleet median ratio 1.01), so the gears above second are compressed in log
    space, first and second kept, until top gear at redline equals the target
    top speed (vanilla data often keeps the low gears exact, e.g. the 370Z).
    """
    gears = car.gears[:MAX_GEARS]
    reference = min(car.gears, key=lambda g: abs(g - 1.0))
    p361 = 1 / (car.final_drive * reference)
    rel = [reference / g for g in gears]
    unit_mph = p361 * car.drive_radius * car.redline * math.pi / 30 * 2.23694  # mph at rel = 1
    target_rel = top_speed_mph / unit_mph
    anchor = 1 if len(rel) > 2 and rel[1] < target_rel else 0
    if len(rel) > anchor + 1 and rel[-1] > target_rel > rel[anchor]:
        base = rel[anchor]
        alpha = math.log(target_rel / base) / math.log(rel[-1] / base)
        rel = rel[: anchor + 1] + [base * (r / base) ** alpha for r in rel[anchor + 1 :]]
    p160 = min(top_speed_mph, rel[-1] * unit_mph)
    return rel, reference / car.reverse, p361, p160


def _apply_decoded_visual_params(car: ForzaCar, base: VO3D, put, out: dict[int, float]) -> None:
    rock = engine_rock_angle(car)
    if rock is not None:
        put(512, rock, f"Forza EngineMountingDirection={car.engine_mounting}")
    if car.rear_solid_axle and base.get(592) >= 0:
        for pid, val in ((591, 0.0), (592, -1.0), (593, 0.0)):
            put(pid, val, "Forza solid rear axle (SuspensionPhysicsTypeID=1 or CamberChangeRatioCompression=0)")
    put(595, WHEEL_LATERAL_FLEX_SCALE, "FUN_00873B00 visual wheel lateral flex scale (150/150 vanilla)")
    for pid in DEAD_PIDS:
        out.pop(pid, None)


def build_vo3d(
    host: Host, car: ForzaCar, torque_scale: float | None = None, scale_cameras: bool = False
) -> tuple[VO3D, list[Change]]:
    """Host VO3D with the parameters derivable from the Forza car replaced."""
    base = host.vo3d
    out: dict[int, float] = dict(base.params)
    changes: list[Change] = []

    def put(pid: int, value: float, rule: str) -> None:
        old = base.params.get(pid)
        out[pid] = float(value)
        changes.append(Change(pid, old, float(value), rule))

    host_mass = base.get(0)
    mass_ratio = car.mass / host_mass
    put(0, car.mass, "Forza body mass")
    for pid in MASS_SCALED:
        put(pid, base.get(pid) * mass_ratio, f"host x mass ratio {mass_ratio:.3f}")
    width, height, length = car.block
    if width and height and length:
        boxes = (height**2 + length**2, width**2 + length**2, width**2 + height**2)
        for pid, k, box in zip((15, 16, 17), INERTIA_K, boxes):
            put(pid, k * car.mass * box / 12, f"{k} x box inertia ({width:.2f} x {height:.2f} x {length:.2f} m)")

    # Engine.
    peak_nm, peak_rpm = car.peak_torque
    peak_kw, _ = car.peak_power
    if torque_scale is None:
        torque = torque_power_rule(car)
        rule = f"fit exp(3.235) x {peak_nm:.0f} Nm ^ 0.121 x {peak_kw:.0f} kW ^ 0.450"
    else:
        torque = torque_scale * peak_nm
        rule = f"{torque_scale} x {peak_nm:.0f} Nm"
    put(18, torque, rule)
    put(42, car.redline, "Forza RedlineRPM")
    idle, redline = base.get(40), car.redline
    span = redline - idle
    put(524, _clamp((peak_rpm - idle) / span, CLAMP[524]), f"Forza torque peak at {peak_rpm:.0f} rpm")
    put(
        522,
        _clamp(car.torque_at(idle) / peak_nm * CURVE_SCALE[0], CLAMP[522]),
        f"{CURVE_SCALE[0]} x Forza torque at {idle:.0f} rpm / peak",
    )
    put(
        523,
        _clamp(car.torque_at(redline) / peak_nm * CURVE_SCALE[1], CLAMP[523]),
        f"{CURVE_SCALE[1]} x Forza torque at redline / peak",
    )

    # Gearbox and top speed.
    target = min(TOP_SPEED_FIT[0] + TOP_SPEED_FIT[1] * car.top_speed_mph, TOP_SPEED_CAP)
    rel, reverse, p361, p160 = gear_set(car, target)
    put(360, car.drive_radius, f"Forza {car.drive} tyre radius")
    put(361, p361, f"1 / (final drive {car.final_drive} x reference gear)")
    put(282, len(rel), f"{len(car.gears)} Forza forward gears, DSF holds {MAX_GEARS}")
    put(275, reverse, "reverse / reference gear")
    for i, r in enumerate(rel):
        put(276 + i, r, "Forza gear, upper gears compressed to the top speed")
    put(160, p160, f"fit from Forza top speed {car.top_speed_mph:.0f} mph")

    # Drivetrain.
    if car.drive == "FWD":
        put(371, 1.0, "FWD")
    elif car.drive == "RWD":
        put(371, 0.0, "RWD")
    else:
        put(371, _clamp(1 - car.rear_split, CLAMP[371]), f"AWD, Forza rear split {car.rear_split}")

    # Geometry. forza2dsf keeps the host's axle midpoint and moves the hubs to the
    # Forza wheelbase, so the CoG goes there too.
    put(392, car.wheelbase, "Forza wheelbase (= UPVH hub wheelbase in vanilla data)")
    # Steering lock: the front wheels turn as far as Forza turns them and no further,
    # so the tyre stays where Forza's body leaves room for it (research/handling.md,
    # "Steering lock").
    put(298, car.steer_max_angle, "Forza SteerMaxAngle")
    front = _clamp(car.front_weight, FRONT_WEIGHT_CLAMP)
    put(32, host.axle_mid + (front - 0.5) * car.wheelbase, f"CoG at {front:.2f} front weight")
    _apply_decoded_visual_params(car, base, put, out)

    if scale_cameras:
        host_wheelbase = base.params.get(392, host.wheelbase)
        z_scale = car.wheelbase / host_wheelbase
        for vector in CAMERA_VECTORS:
            pid = vector[2]  # only the fore/aft component; heights stay the host's
            if pid in base.params:
                put(pid, base.params[pid] * z_scale, f"camera z x wheelbase ratio {z_scale:.3f}")

    return VO3D(base.spool_id, out, base.version), changes


# --- archive I/O -----------------------------------------------------------------------


def replace_vo3ds(archive: Path, out_path: Path, vo3ds: dict[int, VO3D]) -> None:
    """Write a copy of `archive` with the VO3D of each spool ID in `vo3ds` replaced."""
    if out_path.resolve() == archive.resolve():
        raise SystemExit("refusing to overwrite the input archive")
    from dsfforza.formats.chnk import entry_size

    with archive.open("rb") as stream:
        root = read_chunk(stream, 0)
        for spool_id, vo3d in vo3ds.items():
            nonr = full_nonr(stream, root.entries, spool_id)
            child(nonr, "VO3D").payload = vo3d.build()
            if entry_size(nonr) > NONR_LIMIT:
                raise SystemExit(
                    f"{spool_id}: NONR would be {entry_size(nonr):#x} bytes, over the {NONR_LIMIT:#x} spool slot"
                )
        with out_path.open("wb") as out:
            write_chunk(out, stream, root.entries, root.version)


# --- CLI -------------------------------------------------------------------------------


def fmt(value: float | None) -> str:
    return "-" if value is None else f"{value:.6g}"


def cmd_dump(args: argparse.Namespace) -> None:
    host = load_host(args.archive, args.id)
    v = host.vo3d
    print(
        f"# spool {v.spool_id}, VO3D v{v.version}, {len(v.params)} parameters; "
        f"hubs: wheelbase {host.wheelbase:.3f}, track {host.track:.3f}, axle mid z {host.axle_mid:.3f}"
    )
    ids = sorted(set(v.params) | (set(PARAMS) if args.all else set()))
    print("id\tname\tvalue\tdefault\tunit")
    for pid in ids:
        p = PARAMS.get(pid)
        value = v.params.get(pid)
        print(
            f"{pid}\t{name(pid)}\t{fmt(value) if value is not None else '(default)'}\t"
            f"{fmt(p.default) if p else '?'}\t{p.unit if p else ''}"
        )


def _build(args: argparse.Namespace) -> tuple[Host, ForzaCar, VO3D, list[Change]]:
    host = load_host(args.archive, args.id, args.lua)
    car = load_forza(args.car, args.db)
    vo3d, changes = build_vo3d(host, car, args.torque_scale, args.scale_cameras)
    peak_nm, peak_rpm = car.peak_torque
    kw, kw_rpm = car.peak_power
    print(
        f"# {car.media} ({Path(car.source).name}): {car.mass:.0f} kg, {car.drive}, {peak_nm:.0f} Nm @ "
        f"{peak_rpm:.0f}, {kw:.0f} kW @ {kw_rpm:.0f}, redline {car.redline:.0f}, {len(car.gears)} gears, "
        f"top {car.top_speed_mph:.0f} mph, wheelbase {car.wheelbase:.3f}",
        file=sys.stderr,
    )
    if host.stats:
        s = host.stats
        print(
            f"# host {host.spool_id}: Lua {s.get('WeightMetric')} kg, {s.get('TorqueMetric')} Nm, "
            f"{s.get('PowerMetric')} kW, {s.get('Drivetrain')}",
            file=sys.stderr,
        )
    if abs(host.wheelbase - car.wheelbase) > 0.02:
        print(
            f"# note: the archive's hub wheelbase is {host.wheelbase:.3f} m; run forza2dsf (hub patch) "
            "first so geometry and handling agree",
            file=sys.stderr,
        )
    print("id\tname\thost\tnew\trule", file=sys.stderr)
    for c in changes:
        print(f"{c.pid}\t{name(c.pid)}\t{fmt(c.old)}\t{fmt(c.new)}\t{c.rule}", file=sys.stderr)
    return host, car, vo3d, changes


def cmd_build(args: argparse.Namespace) -> None:
    _, _, vo3d, _ = _build(args)
    if args.out:
        args.out.write_bytes(vo3d.build())
        print(f"wrote {args.out} ({len(vo3d.params)} parameters)", file=sys.stderr)


def cmd_apply(args: argparse.Namespace) -> None:
    _, _, vo3d, _ = _build(args)
    replace_vo3ds(args.archive, args.out, {args.id: vo3d})
    print(f"wrote {args.out}", file=sys.stderr)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(required=True)

    dump = sub.add_parser("dump", help="print a vehicle's VO3D with parameter names")
    dump.add_argument("archive", type=Path)
    dump.add_argument("--id", type=int, required=True, help="base spool ID")
    dump.add_argument("--all", action="store_true", help="also list named parameters the VO3D leaves at default")
    dump.set_defaults(func=cmd_dump)

    for command, func, help_text in (
        ("build", cmd_build, "derive a VO3D for a Forza car (report, optional .bin)"),
        ("apply", cmd_apply, "derive a VO3D and write it into a copy of the archive"),
    ):
        p = sub.add_parser(command, help=help_text)
        p.add_argument("archive", type=Path, help="archive holding the host vehicle at --id")
        if command == "apply":
            p.add_argument("out", type=Path)
        p.add_argument("--id", type=int, required=True, help="base spool ID of the host vehicle")
        p.add_argument("--car", required=True, help="Forza media name, e.g. NIS_370Z_10")
        p.add_argument(
            "--db",
            type=Path,
            action="append",
            required=True,
            help="gamedb.slt (FH1 and/or FM4); the first that has the car is used",
        )
        p.add_argument("--lua", type=Path, help="vehiclestats.lua (optional, only for reporting the host)")
        p.add_argument(
            "--torque-scale",
            type=float,
            help="p18 = scale x Forza peak Nm instead of the fleet fit (vanilla median 1.38)",
        )
        p.add_argument(
            "--scale-cameras",
            action="store_true",
            help="scale the host's camera mounts fore/aft by the wheelbase ratio",
        )
        if command == "build":
            p.add_argument("--out", type=Path, help="write the VO3D payload here")
        p.set_defaults(func=func)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
