"""Driver: San Francisco VO3D binary handling parameter table.

VO3D is the sparse handling override list in each vehicle's full entry
(VEHC N, NONR/VO3D):

    u16 spool_id, u16 0, "VO3D", u32 version=1, u32 count,
    count x {u16 param_id, u16 0xAAAA, f32 value}

Driver.exe copies a static default for each of its 607 parameters into the
vehicle specification, then writes each listed value over it
(FUN_0088BD60: spec + 0x2C70 + 4 * id). research/handling.md lists what the
parameters mean and how that was established.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

HEADER = struct.Struct("<HH4sII")
RECORD = struct.Struct("<HHf")
FILL = 0xAAAA
PARAM_COUNT = 607

# --- parameter table ------------------------------------------------------------------
# id: (name, unit, evidence). "default" is the value Driver.exe uses when a VO3D
# leaves the ID out (evaluated from the initializer FUN_0088AC20).
# Evidence: S = confirmed-static (code read), D = data correlation across the
# 150 vanilla vehicles or the Forza pairs, H = hypothesis.


@dataclass(frozen=True)
class Param:
    name: str
    unit: str
    default: float
    evidence: str


PARAMS: dict[int, Param] = {
    0: Param("mass", "kg", 1700, "S: spec printer 'mass'; D: = Lua WeightMetric (r 0.99)"),
    1: Param("spring_rate", "game", 1000, "S: suspension force = p1 * compression (x p505 on one axle)"),
    2: Param("damper_rate", "game", 770, "S: suspension force += p2 * velocity (x p506 on one axle)"),
    3: Param("suspension_travel", "m", 0.3, "S: compression clamp, force ramps beyond it"),
    4: Param("suspension_min", "m", 0, "S: lower compression clamp / bump stop start"),
    13: Param("rolling_resistance", "N/(m/s) x4", 15, "S: force -= 0.25 * p13 * |v| (spec printer, FUN_008B2DF0)"),
    14: Param(
        "angular_damping",
        "game",
        0.005,
        "S: FUN_008BE990 angular velocity damping torque -p14 * I / p26 * omega",
    ),
    15: Param("inertia_x", "kg m^2", 6200, "S: inertia diagonal (FUN_008B14F0); D: scales with mass x size"),
    16: Param("inertia_y", "kg m^2", 12500, "S: inertia diagonal, yaw; D: scales with mass x size"),
    17: Param("inertia_z", "kg m^2", 3200, "S: inertia diagonal, roll; D: scales with mass x size"),
    18: Param("engine_peak_torque", "game Nm", 500, "S: engine torque = p18 x curve x throttle; D: ~1.5 x real Nm"),
    24: Param("launch_speed_limit", "?", 10, "S: launch/burnout assist (FUN_008BCBB0)"),
    25: Param("ride_offset", "m", 0, "S: subtracted from suspension length (FUN_0088D620)"),
    26: Param("inertia_scale", "x", 1, "S: multiplies the inertia vector (FUN_008B14F0)"),
    30: Param("cog_y", "m", 0.2, "S: model-space CoG height; all hierarchy positions are shifted by -p30"),
    32: Param("cog_z", "m", 0, "S: model-space CoG fore/aft; D: implies 53% median front weight"),
    38: Param(
        "front_crush_zone_length",
        "m",
        0,
        "S: FUN_0087F730/87F9C0/874700 linear front crush zone from +0.5*L back by p38 m",
    ),
    39: Param(
        "rear_crush_zone_length",
        "m",
        0,
        "S: FUN_0087F730/87F9C0/874700 linear rear crush zone from -0.5*L forward by p39 m",
    ),
    40: Param("idle_rpm", "rpm", 2383, "S: gearbox E[1]: torque curve start, downshift point"),
    42: Param("redline_rpm", "rpm", 13000, "S: gearbox E[2]: torque curve end, upshift base; D: = Forza RedlineRPM"),
    138: Param(
        "damage_radius_scale",
        "x",
        1,
        "S: FUN_008858F0 multiplies per-panel impact damage propagation radius",
    ),
    140: Param("gravity", "m/s^2", -17, "S: static sag = -p140 * p0 / p1; no vanilla car overrides it"),
    141: Param("gravity_air", "m/s^2", -17, "S: FUN_008BE410, FUN_008BCAF0"),
    160: Param("top_speed_limit", "mph", 160, "S: spec printer 'limit topSpeed' (x 0.447 to m/s)"),
    166: Param("launch_throttle", "0..1", 0.9, "S: launch/burnout assist throttle threshold"),
    183: Param("upshift_fraction", "x redline", 0.9, "S: auto upshift when rpm > p183 * p42 (FUN_008C3CF0)"),
    184: Param("shift_fraction_b", "x redline", 0.7, "S: gearbox E[0xC]"),
    185: Param("shift_fraction_c", "x redline", 0.85, "S: gearbox E[0xE]"),
    186: Param("shift_fraction_d", "x redline", 0.95, "S: gearbox E[0xF]"),
    187: Param("reverse_speed_limit", "mph x 1.5", 50, "S: FUN_008B2DF0: p187 * 0.6705 m/s"),
    188: Param("suspension_droop_max", "m", 0.2, "S: FUN_0088D620 clamp"),
    239: Param("launch_assist", "bool", 1, "S: enables the launch/burnout block"),
    275: Param("gear_reverse", "x ref", -0.35, "S: speed ratio of reverse (forced negative)"),
    276: Param("gear_1", "x ref", 0.38, "S: speed per rpm relative to the reference gear"),
    277: Param("gear_2", "x ref", 0.52, "S"),
    278: Param("gear_3", "x ref", 0.66, "S"),
    279: Param("gear_4", "x ref", 0.81, "S"),
    280: Param("gear_5", "x ref", 0.95, "S"),
    281: Param("gear_6", "x ref", 1, "S"),
    282: Param("gear_count", "count", 6, "S: number of forward gears (read as int)"),
    292: Param("suspension_droop_min", "m", -1, "S: FUN_0088D620 clamp"),
    298: Param("steer_max_angle", "deg", 35, "S: x pi/180 in FUN_008B2DF0 and the steering code"),
    310: Param("unused_p310", "-", 0, "S: unread in Driver.exe 1.04 (FUN_0088AC20 default + debug VEdit only)"),
    313: Param("unused_p313", "-", -0.06, "S: unread in Driver.exe 1.04 (FUN_0088AC20 default + debug VEdit only)"),
    349: Param(
        "balance_handbrake_shift",
        "0..1",
        0,
        "S: FUN_008BD9B0 front/rear axle balance shift while handbrake is active",
    ),
    350: Param(
        "balance_reverse_shift",
        "0..1",
        0,
        "S: FUN_008BD9B0 front/rear axle balance shift under throttle while reversing",
    ),
    351: Param(
        "balance_steer_yaw_shift",
        "0..1",
        0,
        "S: FUN_008BD9B0 front/rear axle balance shift from steering/yaw mismatch",
    ),
    355: Param("engine_inertia", "game", 0.0035, "S: gearbox E[0x13]: engine rpm integrates dt / p355"),
    356: Param("driveline_inertia", "game", 0.003, "S: gearbox E[0x14]: dt / p356"),
    357: Param("engine_friction_0", "game", 0.1, "S: friction torque = (p359|w| + p358) w + p357"),
    358: Param("engine_friction_1", "game", 0.0035, "S"),
    359: Param("engine_friction_2", "game", 0, "S"),
    360: Param("wheel_radius", "m", 0.3, "S: v = gear x p361 x p360 x rpm x pi/30; D: = Forza tyre radius"),
    361: Param("drive_ratio", "1/ratio", 0.25, "S: see p360; D: = 1 / (final drive x reference gear)"),
    362: Param("p362", "?", 0.25, "S: gearbox E[0x1A] threshold"),
    364: Param("rev_limit_band", "x idle", 0.2, "S: gearbox E[0x15]"),
    365: Param("launch_ramp", "?", 100, "S: launch/burnout assist"),
    366: Param("p366", "0..1", 0.2, "S: FUN_008B2DF0 (1 - p366) x 0.8; D: rises with model year"),
    367: Param(
        "tyre_lat_stiffness", "game", 9000, "S: FUN_008B8110 lateral force = slip angle (+0x130) x p367 (x p517 rear)"
    ),
    368: Param("tyre_grip", "game", 1080, "S: tyre force limit x load; D: r 0.95 with mass"),
    369: Param(
        "tyre_long_stiffness", "game", 9000, "S: FUN_008B8110 longitudinal force = slip ratio (+0x13C) x 4 p369 x 10"
    ),
    371: Param("front_drive_share", "0..1", 0, "S: drive split (1 - p371) rear, p371 front; D: 1 on every FWD car"),
    375: Param(
        "drift_grip_boost",
        "x",
        0.2,
        "S: FUN_008BD9B0 extra tyre force-limit multiplier during slip > p353 above p411",
    ),
    376: Param("tyre_mu_slip_scale", "m/s", 10, "S: mu = p376 p378 / (p376 + slip) + p377"),
    377: Param("tyre_mu_sliding", "x", 0.9, "S: see p376"),
    378: Param("tyre_mu_peak_extra", "x", 0.45, "S: see p376"),
    392: Param("wheelbase", "m", 2, "D: equals the UPVH hub wheelbase on 140/140 four-wheel vehicles"),
    410: Param("unused_p410", "-", 1, "S: unread in Driver.exe 1.04 (FUN_0088AC20 default + debug VEdit only)"),
    433: Param("camera_head_look_x", "m", 0, "S: FUN_005B62E0, FUN_005B77E0 cockpit camera look-at X offset from eye"),
    434: Param(
        "camera_head_look_y",
        "m",
        0,
        "S: FUN_005B62E0, FUN_005B77E0 cockpit camera look-at absolute Y in vehicle space",
    ),
    435: Param(
        "camera_head_look_z",
        "m",
        -10,
        "S: FUN_005B62E0, FUN_005B77E0 cockpit camera look-at Z offset from eye",
    ),
    438: Param(
        "camera_head_roll_smooth",
        "0..1",
        0.05,
        "S: FUN_005B62E0, FUN_005B77E0, FUN_005B8350 cockpit horizon-roll smoothing factor",
    ),
    443: Param(
        "camera_head_roll_track",
        "x",
        0.8,
        "S: FUN_005B67A0 cockpit camera roll-tracking multiplier on vehicle body roll",
    ),
    451: Param("camera_head_rear_x", "m", 0, "S: FUN_005B6420 cockpit look-back eye X (model space)"),
    452: Param(
        "camera_head_rear_y", "m", 0.8, "S: FUN_005B6420 cockpit look-back eye Y (model space, same frame as p431)"
    ),
    453: Param(
        "camera_head_rear_z", "m", 0.3, "S: FUN_005B6420 cockpit look-back eye -Z (model space, same sign as p432)"
    ),
    454: Param("camera_head_rear_look_x", "m", 0, "S: FUN_005B6420 cockpit look-back target X (model space)"),
    455: Param(
        "camera_head_rear_look_y",
        "m",
        0,
        "S: FUN_005B6420 cockpit look-back target Y (model space, same frame as p434)",
    ),
    456: Param("camera_head_rear_look_z", "m", 10, "S: FUN_005B6420 cockpit look-back target -Z (+10 looks backward)"),
    458: Param(
        "camera_head_look_right_deg",
        "deg",
        45,
        "S: FUN_005B7EE0, FUN_007E3590 cockpit look-right max yaw angle",
    ),
    469: Param("p469", "?", 100000, "S: FUN_0088D620"),
    492: Param(
        "front_crush_max",
        "m",
        0,
        "S: FUN_0087F730, FUN_008831F0, FUN_00873B00, FUN_005B51C0 max front crush displacement",
    ),
    493: Param(
        "rear_crush_max",
        "m",
        0,
        "S: FUN_0087F730, FUN_008831F0, FUN_00873B00 max rear crush displacement",
    ),
    502: Param(
        "damage_front_wheel_toe",
        "rad",
        2,
        "S: FUN_008BF7B0, FUN_00874EA0 front-wheel steer/toe deflection blended in under front crush damage",
    ),
    503: Param(
        "engine_fire_damage_threshold",
        "0..1",
        0.75,
        "S: FUN_00885E80 vehicle damage threshold above which engine critical/fire factor ramps to 1",
    ),
    504: Param(
        "front_struct_damage_cap",
        "0..1",
        0.3,
        "S: FUN_008858F0 -> FUN_00885050 -> FUN_0089DCF0 caps role-37 front structure damage before panel loss",
    ),
    505: Param("spring_axle_scale", "x", 1, "S: multiplies p1 on one axle"),
    506: Param("damper_axle_scale", "x", 1.25, "S: multiplies p2 on one axle"),
    507: Param("spring_progression", "x", 0, "S: p1 x (1 + p507 x compression / p3)"),
    508: Param("damper_rebound_scale", "x", 2, "S: damper force when extending"),
    509: Param("aero_drag", "game", 0, "S: force -= p509 v^2 (spec printer)"),
    512: Param(
        "engine_torque_rock_angle",
        "rad",
        0,
        "S: FUN_008BEE70 engine torque reaction axis (sin p512, 0, -cos p512): 0 roll, -pi/2 transverse pitch",
    ),
    513: Param("unused_p513", "-", 2000, "S: unread in Driver.exe 1.04 (FUN_0088AC20 default + debug VEdit only)"),
    516: Param("shift_time", "s", 0.2, "S: gearbox E[0x1D] = p516 x 25 frames"),
    517: Param("tyre_rear_lat_scale", "x", 1, "S: FUN_008B8110 multiplies p367 on the rear wheels (+0x15C = 0)"),
    522: Param("torque_at_idle", "x peak", 0.6, "S: torque curve value at p40"),
    523: Param("torque_at_redline", "x peak", 0.75, "S: torque curve value at p42"),
    524: Param("torque_peak_position", "0..1", 0.45, "S: (rpm - p40) / (p42 - p40) where torque = p18"),
    527: Param(
        "roll_center_front_y",
        "m",
        0,
        "S: FUN_008BD170 vertical offset of front tyre force application along vehicle up",
    ),
    528: Param(
        "roll_center_rear_y",
        "m",
        0,
        "S: FUN_008BD170 vertical offset of rear tyre force application along vehicle up",
    ),
    529: Param("handbrake_mu_base", "x", 1, "S: tyre model when handbrake > 0.5"),
    530: Param("handbrake_mu_extra", "x", 0.5, "S"),
    531: Param("handbrake_mu_slip", "m/s", 15, "S"),
    532: Param("air_stabilize_gain", "game", 0, "S: FUN_008BE410 airborne pitch/roll attitude stabilization gain"),
    540: Param(
        "camera_head_max_fov",
        "deg",
        100,
        "S: FUN_005B77E0, FUN_005B8350 cockpit FOV at full speed (lerped from p436)",
    ),
    542: Param(
        "camera_head_speed_shift_z",
        "m",
        0.2,
        "S: FUN_005B8350 cockpit forward camera shift at top speed",
    ),
    546: Param(
        "camera_bonnet_rear_y",
        "m",
        0.9,
        "S: FUN_005CCEA0 bonnet look-back Y (adds 0.30 m BONNET_LIFT above ground like p536)",
    ),
    547: Param(
        "camera_bonnet_rear_z",
        "m",
        -0.8,
        "S: FUN_005CCEA0 bonnet look-back Z in model space (+Z forward, like p537)",
    ),
    561: Param(
        "camera_head_speed_curve",
        "-1..1",
        -1,
        "S: FUN_005B6660 cockpit speed-effect curve blend (-1 ease-out, 0 linear, +1 ease-in)",
    ),
    569: Param("clutch_stiffness", "game", 1, "S: gearbox E[0x21]"),
    570: Param("clutch_torque", "x p18", 4, "S: clutch limit = p570 x p18 x 0.25"),
    571: Param(
        "mirror_left_limit_x",
        "m",
        0.1,
        "S: FUN_00874B00 -> FUN_0086DF80 -> FUN_0086E2A0 role-40 (+X) dangling mirror swing clamp X",
    ),
    572: Param(
        "mirror_left_limit_y",
        "m",
        0.05,
        "S: FUN_00874B00 -> FUN_0086E2A0 role-40 dangling mirror swing clamp Y",
    ),
    573: Param(
        "mirror_left_limit_z",
        "m",
        0.2,
        "S: FUN_00874B00 -> FUN_0086E2A0 role-40 dangling mirror swing clamp Z",
    ),
    574: Param(
        "mirror_left_arm_x",
        "m",
        0.15,
        "S: FUN_00874B00 -> FUN_0086DF80 role-40 dangling mirror pendulum arm offset X",
    ),
    575: Param(
        "mirror_left_arm_y",
        "m",
        0.05,
        "S: FUN_00874B00 -> FUN_0086DF80 role-40 dangling mirror pendulum arm offset Y",
    ),
    576: Param(
        "mirror_left_arm_z",
        "m",
        -0.075,
        "S: FUN_00874B00 -> FUN_0086DF80 role-40 dangling mirror pendulum arm offset Z",
    ),
    577: Param(
        "mirror_right_limit_x",
        "m",
        0.05,
        "S: FUN_00874B00 -> FUN_0086DF80 -> FUN_0086E2A0 role-41 (-X) dangling mirror swing clamp X",
    ),
    578: Param(
        "mirror_right_limit_y",
        "m",
        0.25,
        "S: FUN_00874B00 -> FUN_0086E2A0 role-41 dangling mirror swing clamp Y",
    ),
    579: Param(
        "mirror_right_limit_z",
        "m",
        0.3,
        "S: FUN_00874B00 -> FUN_0086E2A0 role-41 dangling mirror swing clamp Z",
    ),
    580: Param(
        "mirror_right_arm_x",
        "m",
        -0.15,
        "S: FUN_00874B00 -> FUN_0086DF80 role-41 dangling mirror pendulum arm offset X",
    ),
    581: Param(
        "mirror_right_arm_y",
        "m",
        0.05,
        "S: FUN_00874B00 -> FUN_0086DF80 role-41 dangling mirror pendulum arm offset Y",
    ),
    582: Param(
        "mirror_right_arm_z",
        "m",
        -0.075,
        "S: FUN_00874B00 -> FUN_0086DF80 role-41 dangling mirror pendulum arm offset Z",
    ),
    583: Param(
        "camera_head_look_left_shift_z",
        "m",
        0,
        "S: FUN_005B7EE0 cockpit Z shift when looking toward driver side window",
    ),
    584: Param("camera_head_look_left_deg", "deg", 45, "S: FUN_005B7EE0 cockpit look-left max yaw angle"),
    585: Param(
        "wheel_kingpin_offset",
        "m",
        0,
        "S: FUN_0088F630 -> spec+0x4904 -> FUN_00873B00 visual steering kingpin X scrub offset",
    ),
    586: Param(
        "wheel_kingpin_inclination",
        "dx/dy",
        0.1,
        "S: FUN_0088F630 -> spec+0x4908 -> FUN_00873B00 kingpin axis X tilt",
    ),
    587: Param("wheel_caster", "dz/dy", 0.1, "S: FUN_0088F630 -> spec+0x4910 -> FUN_00873B00 kingpin axis Z tilt"),
    588: Param(
        "susp_front_arm_length",
        "m",
        0,
        "S: FUN_0088F630 -> spec+0x4918 -> FUN_00873B00 visual front camber swing arm length",
    ),
    589: Param(
        "susp_front_camber_gain",
        "rad/m|<0",
        0,
        "S: FUN_0088F630 -> spec+0x4920 -> FUN_00873B00 front camber gain (>=0 IRS, <0 solid axle)",
    ),
    590: Param(
        "susp_front_camber_rest_y",
        "m",
        0,
        "S: FUN_0088F630 -> spec+0x4928 -> FUN_00873B00 neutral front suspension height",
    ),
    591: Param(
        "susp_rear_arm_length",
        "m",
        0,
        "S: FUN_0088F630 -> spec+0x491C -> FUN_00873B00 visual rear camber swing arm length",
    ),
    592: Param(
        "susp_rear_camber_gain",
        "rad/m|<0",
        0,
        "S: FUN_0088F630 -> spec+0x4924 -> FUN_00873B00 rear camber gain (>=0 IRS, <0 solid axle)",
    ),
    593: Param(
        "susp_rear_camber_rest_y",
        "m",
        0,
        "S: FUN_0088F630 -> spec+0x492C -> FUN_00873B00 neutral rear suspension height",
    ),
    594: Param(
        "enable_tyre_smoke",
        "bool",
        1,
        "S: FUN_0088F630 -> spec+0x4930 -> FUN_00877720 enables tyre smoke/skid particles (0xb, 0xc)",
    ),
    595: Param(
        "wheel_lateral_flex_scale",
        "x",
        0,
        "S: FUN_00873B00 scales visual wheel lateral shift (150/150 vanilla set 0.5)",
    ),
    598: Param(
        "camera_chase_pivot_z",
        "m",
        0,
        "S: FUN_005B0400, FUN_005B0A90 chase camera pivot Z offset in vehicle space",
    ),
    599: Param(
        "camera_chase_pivot_y",
        "m",
        0,
        "S: FUN_005B0400, FUN_005B0A90 chase camera pivot Y offset (equals p30 to cancel CoG shift)",
    ),
    600: Param(
        "camera_chase_speed_pullback_z",
        "m",
        1,
        "S: FUN_005B0A90 chase camera Z pullback at full speed",
    ),
    601: Param(
        "camera_chase_speed_pivot_z",
        "m",
        1.5,
        "S: FUN_005B0A90 chase camera speed-sensitive pivot Z shift",
    ),
    604: Param(
        "dual_rear_tyres",
        "bool",
        0,
        "S: FUN_0086D9F0 draws twin side-by-side skidmarks on rear axles (dually trucks/buses)",
    ),
}

# Camera mounts (FUN_0088DF80 / FUN_0088E230: vec3 per camera index). Scaled with body size.
CAMERA_VECTORS = [
    (300, 301, 302),
    (303, 304, 305),
    (327, 328, 329),
    (337, 338, 339),
    (340, 341, 342),
    (394, 395, 396),
    (535, 536, 537),
    (549, 550, 551),
    (552, 553, 554),
]
CAMERA_DEFAULTS = {
    301: 1.05,
    302: 6.7,
    304: 0.2,
    305: -2,
    328: 0.48,
    329: -0.75,
    338: 0.6,
    339: -2.2,
    395: 0.6,
    396: 0.2,
    536: 0.9,
    537: 0.8,
    550: 4.5,
    551: 14,
    553: 1,
    554: -5,
}
for _i, _ids in enumerate(CAMERA_VECTORS):
    for _axis, _pid in zip("xyz", _ids):
        PARAMS.setdefault(
            _pid,
            Param(
                f"camera{_i}_{_axis}",
                "m",
                CAMERA_DEFAULTS.get(_pid, 0),
                "S: camera mount vec3 by camera index (FUN_0088DF80, FUN_0088E230)",
            ),
        )
for _axis, _pid, _default in zip("xyz", (430, 431, 432), (0, 0.3, 0.19)):
    PARAMS.setdefault(
        _pid,
        Param(f"camera_head_{_axis}", "m", _default, "S: camera 0x14 offset from hierarchy marker 0x2F (FUN_0088DF80)"),
    )

# What the engine uses for a parameter a VO3D leaves out: the defaults FUN_0088AC20
# writes into the block before the VO3D records are applied (all 365 it sets; the other
# typed IDs, 223..226 and 264, stay 0). research/handling.md, appendix. A value missing
# from a VO3D means this, not 0: reading it as 0 gave 20 of the 40 test-drive ports an
# explicit 0 for parameters like p526 (traction on soft ground, default 1), p525, p520,
# p521 and the steering terms p381..p384, p390 (research/handling.md, "Off road").
_EXE_DEFAULTS_TEXT = """
    0:1700 1:1000 2:770 3:0.3 4:0 13:15 14:0.005 15:6200 16:12500 17:3200 18:500 24:10 25:0 26:1 30:0.2
    32:0 36:1 37:0.76 38:0 39:0 40:2383 41:12000 42:13000 138:1 139:1.79 140:-17 141:-17 160:160 161:30
    162:50 163:70 166:0.9 183:0.9 184:0.7 185:0.85 186:0.95 187:50 188:0.2 189:1 190:30.9999 239:1 254:0.75
    255:0.85 256:0.95 257:0.9 258:0.7 259:0.5 275:-0.35 276:0.38 277:0.52 278:0.66 279:0.81 280:0.95 281:1
    282:6 292:-1 298:35 299:1 300:0 301:1.05 302:6.7 303:0 304:0.2 305:-2 306:-1 307:1.5 308:60 309:105
    310:0 311:75 312:0.14 313:-0.06 314:3 315:0 316:0 317:0 318:0.13 319:-2 320:1 321:30 322:3 323:-5 324:0
    325:5 326:15 327:0 328:0.48 329:-0.75 330:0.5 331:0.7 332:0.5 333:1 334:0.7 335:0.2 336:3 337:0 338:0.6
    339:-2.2 340:0 341:0 342:0 343:1.221 344:0.03 345:0.485 346:0 347:0 348:0 349:0 350:0 351:0 352:0.2
    353:0.2 354:0.75 355:0.0035 356:0.003 357:0.1 358:0.0035 359:0 360:0.3 361:0.25 362:0.25 363:1.2
    364:0.2 365:100 366:0.2 367:9000 368:1080 369:9000 370:1080 371:0 372:0 373:0.0001 374:0.00015 375:0.2
    376:10 377:0.9 378:0.45 379:1 380:1 381:2 382:0.05 383:10 384:30 385:1.5 386:3 387:2.5 388:1 389:7
    390:3 391:1 392:2 393:1 394:0 395:0.6 396:0.2 397:0 398:0.4 399:-4 400:75 401:0.1 402:0.1 403:0.052
    404:1.5 405:-0.04 406:0.025 407:0.9 408:30 409:0.05 410:1 411:10 412:0.1 413:0.2 414:0.25 415:0.008
    416:-0.001 417:0.02 418:0.3 419:0.125 420:0 421:0.6 422:0.2 423:0 424:0.4 425:4 426:75 427:60 428:90
    429:135 430:0 431:0.3 432:0.19 433:0 434:0 435:-10 436:70 437:1 438:0.05 439:0.052 440:1.2 441:0.05
    442:0 443:0.8 444:10 445:0 446:0 447:0 448:0.001 449:0 450:0 451:0 452:0.8 453:0.3 454:0 455:0 456:10
    457:70 458:45 459:90 460:135 461:0.125 462:0.125 463:0 464:0 465:15 466:15 467:10 468:15 469:100000
    470:15 471:0.6 472:0.6 473:2 474:0.2 475:0 476:0.5 477:0.25 478:0.05 479:2 480:0.3 481:1.5 482:0.05
    483:0.03 484:0.2 485:0.03 486:1.5 487:1.1 488:0.9 489:0.8 490:0.7 491:1 492:0 493:0 494:0 495:0 496:0
    497:1 498:0 499:0 500:0.3 501:1 502:2 503:0.75 504:0.3 505:1 506:1.25 507:0 508:2 509:0 510:0 511:0
    512:0 513:2000 514:2 515:2 516:0.2 517:1 518:0 519:0 520:0.5 521:8 522:0.6 523:0.75 524:0.45 525:1
    526:1 527:0 528:0 529:1 530:0.5 531:15 532:0 533:0.4 534:2 535:0 536:0.9 537:0.8 538:0 539:0 540:100
    541:160 542:0.2 543:80 544:85 545:0 546:0.9 547:-0.8 548:0 549:0 550:4.5 551:14 552:0 553:1 554:-5
    555:0 556:0 557:0 558:0 559:0 560:-1 561:-1 562:-1 563:92.5 564:160 565:0 566:5 567:2 568:1 569:1 570:4
    571:0.1 572:0.05 573:0.2 574:0.15 575:0.05 576:-0.075 577:0.05 578:0.25 579:0.3 580:-0.15 581:0.05
    582:-0.075 583:0 584:45 585:0 586:0.1 587:0.1 588:0 589:0 590:0 591:0 592:0 593:0 594:1 595:0 596:0.5
    597:1 598:0 599:0 600:1 601:1.5 602:0.6 603:0.6 604:0 605:255 606:0
"""
BOOL_PIDS = frozenset({239, 594, 604})  # stored as raw integer bits, not floats
# Statically proven unread by any gameplay code in Driver.exe 1.04 (initialized by
# FUN_0088AC20 and readable only via debug $VEdit$GETP/$VEdit$GETD; research/handling.md).
DEAD_PIDS = frozenset({310, 313, 410, 513})
# Rare single-host / non-car overrides (each at FUN_0088AC20 default on >=134/137 4-wheel
# vanilla cars and >=142/150 total) where unrelated ports should inherit Driver.exe's
# FUN_0088AC20 defaults instead of a donor quirk (research/handling.md, #903):
# - 187: reverse speed cap 30 on 160 Chevelle (1/150)
# - 305: chase target Z override on 217 Stratos + 3 non-cars (4/150)
# - 438, 443: cockpit horizon roll on 226 SLR (1/150)
# - 451, 454: off-centre cockpit look-back X on 224 McLaren F1 + 3 vans (4/150)
# - 456: cockpit look-back target Z on 167 Bus, 257 Beetle + 6 non-cars (8/150)
# - 469: suspension droop term 56000 on 240 CTR3 (1/150)
# - 540: cockpit max FOV 90 on 189 Ford GT (1/150)
# - 544: 60 on 167 Bus + 1 non-car (2/150)
# - 550..554: camera7/8 overrides on 156 C10, 287 TowTruck + trailers/rigs (1..4/150)
# - 568: 0.75 on 287 TowTruck (1/150)
# - 594: tyre smoke disabled on trailers/rigs/buggies/vintage (11/150)
# - 597: inverted audio wheel-slip throttle scale -1 on 129 Spider, 217 Stratos (2/150)
# - 600: chase pullback 0.5 on 194 GT500 (1/150)
# - 601: chase speed pivot Z 0 on 212 Gallardo, 217 Stratos + 3 trailers (5/150)
# - 606: speedometer min mph 15 on 215 Miura (1/150)
DONOR_QUIRK_PIDS = frozenset(
    {
        187,
        305,
        438,
        443,
        451,
        454,
        456,
        469,
        540,
        544,
        550,
        551,
        552,
        553,
        554,
        568,
        594,
        597,
        600,
        601,
        606,
    }
)
# FUN_00873B00 visual wheel lateral flex scale: set to 0.5 on 150/150 vanilla vehicles
# (FUN_0088AC20 default is 0.0).
WHEEL_LATERAL_FLEX_SCALE = 0.5
# FUN_00885E80 engine critical/fire damage threshold: set to 0.9 on 145/147 powered vanilla
# vehicles (135/137 four-wheel cars, 48/48 pairs; FUN_0088AC20 default is 0.75, trailers 1.0).
ENGINE_FIRE_DAMAGE_THRESHOLD = 0.9
# FUN_005B6660 cockpit speed-effect curve blend: linear 0.0 on 142/150 vanilla vehicles
# (132/137 four-wheel cars, 46/48 pairs; 214/216 set +1.0, Desanne 266..268, 277 and
# 2 trailers omit -> FUN_0088AC20 default -1.0).
CAMERA_HEAD_SPEED_CURVE = 0.0


def _bool_bits(i: int) -> float:
    return struct.unpack("<f", struct.pack("<I", i))[0]


EXE_DEFAULTS: dict[int, float] = {
    int(k): (_bool_bits(int(v)) if int(k) in BOOL_PIDS else float(v))
    for k, v in (item.split(":") for item in _EXE_DEFAULTS_TEXT.split())
}


def exe_default(pid: int) -> float:
    """The value the engine uses when a VO3D doesn't set ``pid``."""
    return EXE_DEFAULTS.get(pid, 0.0)


def same_f32(a: float, b: float) -> bool:
    """Equal once stored as a VO3D float."""
    return RECORD.pack(0, 0, a) == RECORD.pack(0, 0, b)


def name(pid: int) -> str:
    return PARAMS[pid].name if pid in PARAMS else f"p{pid}"


@dataclass
class VO3D:
    spool_id: int
    params: dict[int, float]  # insertion order is kept when writing
    version: int = 1

    @classmethod
    def parse(cls, data: bytes) -> VO3D:
        spool_id, _zero, tag, version, count = HEADER.unpack_from(data)
        if tag != b"VO3D":
            raise ValueError(f"not a VO3D: {tag!r}")
        params = {}
        for i in range(count):
            pid, _fill, value = RECORD.unpack_from(data, HEADER.size + i * RECORD.size)
            params[pid] = value
        return cls(spool_id, params, version)

    def build(self) -> bytes:
        out = bytearray(HEADER.pack(self.spool_id, 0, b"VO3D", self.version, len(self.params)))
        for pid, value in self.params.items():
            if not 0 <= pid < PARAM_COUNT:
                raise ValueError(f"parameter {pid} out of range")
            out += RECORD.pack(pid, FILL, value)
        return bytes(out)

    def get(self, pid: int) -> float:
        if pid in self.params:
            return self.params[pid]
        if pid in EXE_DEFAULTS:
            return EXE_DEFAULTS[pid]
        if pid in PARAMS:
            return PARAMS[pid].default
        raise KeyError(f"p{pid} is not in this VO3D and has no known default")


def patch_vo3d(vo3d_data: bytes, params: dict[int, float]) -> bytes:
    """Parse a VO3D blob, update ``params``, and rebuild it."""
    v = VO3D.parse(vo3d_data)
    v.params.update(params)
    return v.build()
