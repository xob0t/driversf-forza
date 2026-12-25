"""Checks for the VO3D defaults and the DSF-first rule that a parameter a set donor
leaves out stays out (src/dsfforza/build/handling.py, handling_dsf.py). No game files.

uv run python tests/test_handling.py     # or: uv run python -m tests handling
"""

from __future__ import annotations

import math
from types import SimpleNamespace

from dsfforza.build import handling as H
from dsfforza.build import handling_dsf as D


def test_exe_defaults():
    # FUN_0088AC20 sets 365 of the 370 typed parameters (research/handling.md, appendix).
    assert len(H.EXE_DEFAULTS) == 365
    # Off-road terms in the tyre model FUN_008B8110: p525 scales the surface grip, p526
    # the drive-torque feedback on soft ground; both 1, not 0.
    assert H.EXE_DEFAULTS[525] == 1.0 and H.EXE_DEFAULTS[526] == 1.0
    assert (H.EXE_DEFAULTS[519], H.EXE_DEFAULTS[520], H.EXE_DEFAULTS[521]) == (0.0, 0.5, 8.0)
    # Steering terms (FUN_008AF860) that 19 test-drive ports got as 0.
    assert [H.EXE_DEFAULTS[p] for p in (381, 383, 384, 390)] == [2.0, 10.0, 30.0, 3.0]
    assert H.same_f32(H.EXE_DEFAULTS[382], 0.05)
    # The named table agrees with the exe wherever it states a default.
    for pid, p in H.PARAMS.items():
        if pid in H.EXE_DEFAULTS and pid not in H.BOOL_PIDS:
            assert H.same_f32(p.default, H.EXE_DEFAULTS[pid]), pid
    # Bools hold raw integer bits.
    assert H.RECORD.pack(239, H.FILL, H.EXE_DEFAULTS[239])[4:] == (1).to_bytes(4, "little")


def test_tyre_stiffness_names():
    # FUN_008B8110 (research/handling.md, "Drive force, drag and coasting", #517): the slip
    # ratio's force takes 4 x p369, the slip angle's p367, times p517 on the rear wheels.
    assert H.name(369) == "tyre_long_stiffness"
    assert H.name(367) == "tyre_lat_stiffness"
    assert H.name(517) == "tyre_rear_lat_scale"


def test_value_reads_the_exe_default():
    params = {0: 1500.0, 526: 1.2}
    assert D.value(params, 526) == 1.2
    assert D.value(params, 525) == 1.0
    assert D.value(params, 390) == 3.0
    assert D.value(params, 223) == 0.0  # typed, no default: stays 0
    assert H.VO3D(1, params).get(521) == 8.0


def test_a_donor_absence_stays_an_absence():
    host = {0: 1500.0, 517: 1.8, 381: 5.0}
    # The donor leaves p526 out: the port leaves it out too (it was written as 0).
    assert D.leave_out(host, {}, 526, D.value({}, 526))
    # The host sets p381, the donor doesn't: the default has to be written over it.
    assert not D.leave_out(host, {}, 381, D.value({}, 381))
    # A real value is always written, a default after an earlier rule's value too.
    assert not D.leave_out(host, {}, 526, 1.2)
    assert not D.leave_out(host, {526: 1.2}, 526, 1.0)


def _forza_car(lock: float) -> H.ForzaCar:
    """A plain RWD coupe as handling.load_forza returns it, with SteerMaxAngle `lock`."""
    return H.ForzaCar(
        media="TEST_Coupe_10", source="", mass=1400.0, front_weight=0.52, cm_height=0.45,
        block=(1.8, 1.2, 4.3), wheelbase=2.6, track_front=1.55, track_rear=1.56,
        bbox_min=(-0.9, 0.0, -2.2), bbox_max=(0.9, 1.3, 2.2), tyre_radius_front=0.32,
        tyre_radius_rear=0.33, drive="RWD", rear_split=1.0, final_drive=3.5,
        gears=[3.5, 2.2, 1.5, 1.2, 1.0, 0.8], reverse=3.4, shift_time=0.2, redline=7000.0,
        stall=800.0, curve_rpm=[1000.0, 4000.0, 7000.0], curve_nm=[250.0, 400.0, 350.0],
        top_speed_mph=170.0, steer_max_angle=lock, drag=0.3, spring_front=80.0, spring_rear=90.0,
    )  # fmt: skip


def test_steering_lock_is_forzas():
    # Issue #54: a donor's larger lock put the tyres through the arches at full lock;
    # p298 is Data_Car.SteerMaxAngle on every port, own-model hosts included.
    host = H.Host(200, H.VO3D(200, {0: 1300.0, 298: 40.0, 379: 1.1, 470: 25.0}), 2.5, 1.5, -0.35, 0.0)
    for lock in (30.0, 36.0, 42.0):
        vo3d, changes = H.build_vo3d(host, _forza_car(lock))
        assert vo3d.params[298] == lock
        assert any(c.pid == 298 and c.new == lock for c in changes)
        # the speed-sensitive steering stays the host's
        assert vo3d.params[379] == 1.1 and vo3d.params[470] == 25.0
    assert D.RULES[298] == "Z" and D.SAME_MODEL_RULES[298] == "Z"
    # so the steering-set donor's p298 is not copied (only rule-H parameters are)
    assert 298 in D.FEEL_GROUPS["steering"]


def test_forza_mode_uses_validated_torque_power_fit():
    # Issue #516: legacy --handling forza retires the unvalidated torque-only TORQUE_FIT
    # and shares the held-out-validated TORQUE_POWER_FIT (rule TP) with handling_dsf.
    assert not hasattr(H, "TORQUE_FIT")
    assert H.TORQUE_POWER_FIT == D.TORQUE_POWER_FIT
    assert H.torque_power_rule is D.torque_power_rule
    host = H.Host(200, H.VO3D(200, {0: 1300.0, 40: 700.0, 298: 40.0}), 2.5, 1.5, -0.35, 0.0)
    car = _forza_car(42.0)
    vo3d, changes = H.build_vo3d(host, car)
    expected = H.torque_power_rule(car)
    assert math.isclose(vo3d.params[18], expected, rel_tol=1e-6)
    assert any(c.pid == 18 and math.isclose(c.new, expected, rel_tol=1e-6) for c in changes)
    # Explicit --torque-scale CLI override still applies when requested.
    vo3d_scaled, _ = H.build_vo3d(host, car, torque_scale=1.5)
    assert math.isclose(vo3d_scaled.params[18], 1.5 * car.peak_torque[0], rel_tol=1e-6)


def test_top_speed_and_shift_time_are_the_cars():
    # Issue #462: p160 is the world speed DSF shows as Forza's top speed (FUN_008994F0,
    # x 1.3 from 160 mph on), with no cap at 160; p516 is Forza's shift time.
    car = _forza_car(42.0)
    car.top_speed_mph = 268.0
    ctx = SimpleNamespace(car=car, base={0: 1300.0}, host={"id": 200, "track": 1.5, "hub_y": -0.35, "axle_mid": 0.0})
    z = D.forza_values(ctx)
    assert abs(z[160] - 268.0 / 1.3) < 1e-6
    assert abs(H.displayed_speed(z[160] / H.MPH) * H.MPH - 268.0) < 1e-6
    assert z[516] == car.shift_time
    # below 22 m/s (49 mph) the shown speed is the world speed
    assert H.world_speed(20.0) == 20.0 and abs(H.displayed_speed(H.world_speed(50.0)) - 50.0) < 1e-9


def test_gearbox_is_forzas():
    # Issue #462: the port's gear count and ratios are Forza's (the host's count gave the
    # Sagaris 6 gears instead of 5, the LFA 5 instead of 6).
    car = _forza_car(42.0)
    rels, reverse, p361 = H.dsf_gearbox(car)
    assert len(rels) == len(car.gears) == 6
    # each gear's speed at the redline is the world speed DSF shows as Forza's
    for rel, gear in zip(rels, car.gears):
        forza = car.redline * math.pi / 30 * car.drive_radius / (gear * car.final_drive)
        dsf = rel * p361 * car.drive_radius * car.redline * math.pi / 30
        assert abs(H.displayed_speed(dsf) - forza) < 1e-6
        if forza <= H.DISPLAY_KNEE:  # below 22 m/s the reduction is Forza's
            assert abs(1 / (rel * p361) - gear * car.final_drive) < 1e-9
    assert reverse < 0 and abs(1 / (reverse * p361) + abs(car.reverse) * car.final_drive) < 1e-9
    # A 7-speed keeps gears 1..5 and its top gear (DSF holds six).
    car.gears = [3.2, 2.2, 1.7, 1.3, 1.06, 0.88, 0.78]
    rels, _, p361 = H.dsf_gearbox(car)
    assert len(rels) == 6
    top = rels[-1] * p361 * car.drive_radius * car.redline * math.pi / 30
    assert abs(H.displayed_speed(top) - car.redline * math.pi / 30 * car.drive_radius / (0.78 * car.final_drive)) < 1e-6


def test_no_per_car_handling_tune_override():
    # Issue #516: per-car calibration (handling_tune / out/cache/handling-tune.json) is
    # removed; builds must ignore any stray handling-tune.json and omit it from reuse keys.
    import json
    import tempfile
    from pathlib import Path
    from unittest import mock

    from dsfforza import cli
    from dsfforza.build import builder_version
    from dsfforza.build import host_select as HS

    assert "handling_tune" not in cli.TOOLS
    assert not hasattr(builder_version, "load_handling_tune")
    assert not hasattr(builder_version, "handling_tune_digest")
    assert "handling_tune" not in builder_version.KEY_NAMES

    car = _forza_car(42.0)
    base = {0: 1400.0, 18: 600.0, 345: 0.5, 298: 40.0, 355: 0.01, 358: 0.006, 360: 0.33, 361: 0.25, 392: 2.6}
    stats = {"WeightMetric": "1400", "PowerMetric": "250", "TorqueMetric": "400", "Drivetrain": "RWD", "Year": "2010"}
    host_rec = {
        "id": 200,
        "params": dict(base),
        "stats": stats,
        "wheelbase": 2.6,
        "track": 1.55,
        "hub_y": -0.35,
        "axle_mid": 0.0,
        "wheels": 4,
        "category": "Sports",
        "model": "Test_Host_2010",
        "problems": [],
    }
    fleet = {200: host_rec}
    specs = D.Specs(1400.0, 250.0, 400.0, "RWD", 2010.0)
    with (
        tempfile.TemporaryDirectory() as tmp,
        mock.patch.object(D, "REPO", Path(tmp)),
        mock.patch.object(D, "load_fleet", return_value=fleet),
        mock.patch.object(H, "load_forza", return_value=car),
        mock.patch.object(D, "ranked_hosts", return_value=([200], set())),
        mock.patch.object(D, "specs_from_forza", return_value=specs),
        mock.patch.object(HS, "forza_info", return_value={"media": car.media}),
        mock.patch.object(HS, "survey", return_value=[]),
    ):
        out_clean, rep_clean = D.apply(base, 200, car.media, [], log=lambda *_: None)
        tune_path = Path(tmp) / "out" / "cache" / "handling-tune.json"
        tune_path.parent.mkdir(parents=True)
        tune_path.write_text(
            json.dumps({f"{car.media}@200": {"18": 9999.0, "345": 0.123, "scale": {"369": 2.0}}}),
            encoding="utf-8",
        )
        out_stray, rep_stray = D.apply(base, 200, car.media, [], log=lambda *_: None)
    assert out_stray == out_clean
    assert out_stray[18] != 9999.0 and out_stray[345] != 0.123
    assert "tuned" not in rep_clean and "tuned" not in rep_stray


def test_heldout_validated_rules_and_limits():
    # Issues #516, #517, #522: held-out-validated handling replacements.
    # F_LIMIT = 0.5 (48/48 folds) and dead DRIFT_FIT / drift_index removed (#517).
    assert D.F_LIMIT == 0.5
    assert not hasattr(D, "DRIFT_FIT")
    assert not hasattr(D, "drift_index")
    assert not hasattr(D.FleetModel, "predict_target")
    # Cockpit driver hand anchors (538/559) are excluded from handling rules (#522).
    assert 538 in D.NOT_HANDLING and 559 in D.NOT_HANDLING
    # Nested-selected table rules and engine inertia A / aero drag H (#516, #522).
    assert D.RULES[1] == "A"
    assert D.RULES[2] == "A"
    assert D.RULES[355] == "A"
    assert 509 not in D.RULES  # keeps host value (H)
    assert D.RULES[13] == "F" and D.RULES[369] == "F"
    assert D.RULES[366] == "A" and D.RULES[367] == "A" and D.RULES[368] == "M"
    # Feel-set donor counts: 5 hosts within 20 model years (48/48 folds for 5 hosts, #522),
    # torque curve as a whole feel set, and 3-host aero drag median (#462).
    assert D.FEEL_DONOR_COUNT == 5
    assert D.FEEL_YEAR_WINDOW == 20
    assert D.DRAG_DONOR_COUNT == 3
    assert D.FEEL_GROUPS["torque_curve"] == (522, 523, 524)


def test_f_limit_clamps_at_half_and_rules_apply():
    # Verify FleetModel.shift clamps at +-0.5 (not +-0.22) and build() applies p355=A, p509=H.
    from unittest import mock

    from dsfforza.build import host_select as HS

    car = _forza_car(42.0)
    car.mass = 2000.0  # heavier than host 1200 kg: p509 must stay host's (H), not mass-scaled
    fleet = {}
    for i, (w, p, t, yr, p1, p2, p13, p355, p358, p369, p509) in enumerate(
        (
            (1200.0, 150.0, 220.0, 1995.0, 2000.0, 2200.0, 6.0, 0.006, 0.005, 7000.0, 0.04),
            (1500.0, 250.0, 380.0, 2005.0, 2600.0, 2900.0, 9.0, 0.009, 0.007, 9000.0, 0.03),
            (1800.0, 350.0, 520.0, 2010.0, 3200.0, 3500.0, 13.0, 0.012, 0.009, 11000.0, 0.02),
            (2200.0, 420.0, 650.0, 2012.0, 3800.0, 4200.0, 18.0, 0.015, 0.011, 13000.0, 0.015),
            (1600.0, 280.0, 410.0, 2008.0, 2800.0, 3100.0, 10.0, 0.010, 0.008, 9500.0, 0.025),
            (1400.0, 220.0, 340.0, 1980.0, 2300.0, 2500.0, 8.0, 0.008, 0.006, 8000.0, 0.02),
        ),
        start=200,
    ):
        fleet[i] = {
            "id": i,
            "params": {
                0: w,
                1: p1,
                2: p2,
                13: p13,
                18: 600.0,
                40: 700.0,
                42: 7000.0,
                160: 140.0,
                275: -0.3,
                276: 0.35,
                277: 0.55,
                278: 0.75,
                279: 1.0,
                282: 4.0,
                298: 40.0,
                345: 0.5,
                355: p355,
                356: 0.01,
                358: p358,
                360: 0.33,
                361: 0.25,
                366: 0.2,
                367: 8500.0,
                368: 1000.0,
                369: p369,
                392: 2.6,
                505: 1.1,
                509: p509,
                538: 0.05,
                559: -0.05,
            },
            "stats": {
                "WeightMetric": str(w),
                "PowerMetric": str(p),
                "TorqueMetric": str(t),
                "Drivetrain": "RWD",
                "Year": str(int(yr)),
            },
            "wheelbase": 2.6,
            "track": 1.55,
            "hub_y": -0.35,
            "axle_mid": 0.0,
            "wheels": 4,
            "category": "Sports",
            "model": f"Test_Host_{i}",
            "problems": [],
        }

    specs = D.Specs(2000.0, 400.0, 600.0, "RWD", 2010.0)
    with (
        mock.patch.object(D, "specs_from_forza", return_value=specs),
        mock.patch.object(HS, "forza_info", return_value={"media": car.media}),
        mock.patch.object(HS, "survey", return_value=[]),
    ):
        # Host 200 (1995) + 201..204 (2005..2012, within 20y of 2010) -> 5 neighbors; 205 (1980, 30y away) excluded.
        ctx = D.context(200, car.media, fleet, [200, 201, 202, 203, 204, 205], car=car, dbs=[])
    assert [n["id"] for n in ctx.neighbors] == [200, 201, 202, 203, 204]
    # Shift on p13 moves further than +-0.22 (old F_LIMIT) and caps at +-0.5.
    shifted = ctx.model.shift(13, 6.0, ctx.host_specs, specs)
    assert shifted > 6.0 * math.exp(0.22)
    assert shifted <= 6.0 * math.exp(0.5) + 1e-9

    new, _ = D.build(ctx, feel="medoid")
    out = dict(ctx.base)
    out.update(new)
    # p509 uses the 3-host median (0.04, 0.03, 0.02 -> 0.03; not mass-scaled to 0.0667).
    assert math.isclose(out[509], 0.03, rel_tol=1e-6)
    # p358 uses FleetModel.predict_p358 on the multi-gear fleet rows.
    want_p358 = ctx.model.predict_p358(out[18], out[42], out[0], D.value(out, 523), specs.power)
    assert want_p358 is not None and math.isclose(out[358], want_p358, rel_tol=1e-6)
    # p355 uses FleetModel rule A prediction (not rule R).
    assert math.isclose(out[355], ctx.model.predict(355, specs), rel_tol=1e-6)
    # p1 and p2 use FleetModel rule A prediction.
    assert math.isclose(out[1], ctx.model.predict(1, specs), rel_tol=1e-6)
    assert math.isclose(out[2], ctx.model.predict(2, specs), rel_tol=1e-6)
    # Cockpit hand anchors 538/559 are untouched.
    assert out[538] == 0.05 and out[559] == -0.05


def test_p358_fit_and_torque_curve_medoid_and_family_behaviour():
    # Issue #462: p358 log-linear fit uses multi-gear rows (excluding single-gear EVs),
    # scales inversely with redline p42 and avoids inheriting high-friction civilian donor p358
    # even on a family host (such as VW_SciroccoR_11 on 274 VW_Scirocco_2010_Civ), while
    # family hosts still keep the host's torque curve and p509.
    from unittest import mock

    from dsfforza.build import host_select as HS

    car = _forza_car(42.0)
    car.mass = 1350.0
    car.redline = 8000.0
    fleet = {}
    # 7 multi-gear hosts + 1 single-gear EV outlier (p282=1, p358=0.09) + host 200 with high civ friction & freak curve
    rows = (
        (
            1350.0,
            150.0,
            220.0,
            2009.0,
            500.0,
            6500.0,
            0.0090,
            0.50,
            0.65,
            0.31,
            0.035,
            5.0,
        ),  # 200: high civ friction + low p524 + high drag
        (1400.0, 200.0, 300.0, 2010.0, 600.0, 6500.0, 0.0060, 0.60, 0.75, 0.50, 0.015, 6.0),  # 201
        (1300.0, 180.0, 260.0, 2008.0, 550.0, 7000.0, 0.0050, 0.60, 0.75, 0.52, 0.012, 6.0),  # 202
        (1500.0, 250.0, 360.0, 2011.0, 680.0, 7500.0, 0.0055, 0.60, 0.72, 0.55, 0.018, 6.0),  # 203
        (1200.0, 140.0, 200.0, 2007.0, 450.0, 7000.0, 0.0040, 0.55, 0.70, 0.53, 0.014, 5.0),  # 204
        (1800.0, 320.0, 480.0, 2010.0, 800.0, 6000.0, 0.0090, 0.65, 0.70, 0.58, 0.020, 6.0),  # 205
        (2100.0, 260.0, 520.0, 2009.0, 720.0, 5500.0, 0.0100, 0.70, 0.65, 0.48, 0.025, 5.0),  # 206
        (
            1700.0,
            111.0,
            370.0,
            2011.0,
            2500.0,
            2000.0,
            0.0900,
            0.30,
            0.50,
            0.30,
            0.035,
            1.0,
        ),  # 207: EV (p282=1, excluded)
    )
    for i, (w, kw, tq, yr, p18, p42, p358, p522, p523, p524, p509, p282) in enumerate(rows, start=200):
        fleet[i] = {
            "id": i,
            "params": {
                0: w,
                1: 2500.0,
                2: 2800.0,
                13: 8.0,
                18: p18,
                40: 650.0,
                42: p42,
                160: 140.0,
                275: -0.3,
                276: 0.35,
                277: 0.55,
                278: 0.75,
                279: 1.0,
                282: p282,
                298: 40.0,
                345: 0.5,
                355: 0.008,
                356: 0.01,
                358: p358,
                360: 0.33,
                361: 0.25,
                366: 0.2,
                367: 8500.0,
                368: 900.0,
                369: 8500.0,
                392: 2.6,
                505: 1.1,
                509: p509,
                522: p522,
                523: p523,
                524: p524,
            },
            "stats": {
                "WeightMetric": str(w),
                "PowerMetric": str(kw),
                "TorqueMetric": str(tq),
                "Drivetrain": "RWD",
                "Year": str(int(yr)),
            },
            "wheelbase": 2.6,
            "track": 1.55,
            "hub_y": -0.35,
            "axle_mid": 0.0,
            "wheels": 4,
            "category": "Sports",
            "model": f"Host_{i}",
            "problems": [],
        }

    specs = D.Specs(1350.0, 200.0, 280.0, "RWD", 2010.0)
    order = [200, 201, 202, 203, 204, 205, 206]
    with (
        mock.patch.object(D, "specs_from_forza", return_value=specs),
        mock.patch.object(HS, "forza_info", return_value={"media": car.media}),
        mock.patch.object(HS, "survey", return_value=[]),
    ):
        ctx = D.context(200, car.media, fleet, order, car=car, dbs=[])
    # Single-gear EV row (207) does not distort p358 prediction; higher redline lowers p358.
    p358_6500 = ctx.model.predict_p358(600.0, 6500.0, 1350.0, 0.75, 200.0)
    p358_8500 = ctx.model.predict_p358(600.0, 8500.0, 1350.0, 0.75, 200.0)
    assert p358_6500 is not None and p358_8500 is not None
    assert p358_8500 < p358_6500
    assert 0.003 < p358_6500 < 0.008

    # Non-family host: torque_curve medoid replaces host 200's freak p524=0.31, p509 uses 3-host median (0.015).
    new, _ = D.build(ctx, feel="medoid")
    out = {**ctx.base, **new}
    assert out[524] > 0.45
    assert math.isclose(out[509], 0.015, rel_tol=1e-6)
    # p358 is NOT inflated by host 200's 0.009 civ friction.
    assert out[358] < 0.007

    # Family host: keeps host's torque_curve (0.31) and p509 (0.035), but still uses fitted p358.
    ctx_fam = D.Context(**{**ctx.__dict__, "family": True})
    new_fam, _ = D.build(ctx_fam, feel="medoid")
    out_fam = {**ctx_fam.base, **new_fam}
    assert math.isclose(out_fam[524], 0.31, rel_tol=1e-6)
    assert math.isclose(out_fam[509], 0.035, rel_tol=1e-6)
    assert out_fam[358] < 0.007


def test_handling_heldout_cache_fingerprint_tracks_config() -> None:
    import importlib.util
    import sys
    from unittest import mock

    from dsfforza import REPO

    spec = importlib.util.spec_from_file_location("handling_heldout", REPO / "tools" / "re" / "handling_heldout.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

    full_pairs = [SimpleNamespace(sid=227, media="NIS_370Z_10"), SimpleNamespace(sid=128, media="ALF_MITO_09")]
    partial_pairs = [SimpleNamespace(sid=227, media="NIS_370Z_10")]
    study_full = SimpleNamespace(pairs=full_pairs)
    study_partial = SimpleNamespace(pairs=partial_pairs)

    base = mod.Study._cache_fingerprint(study_full, [1, 2, 13])
    assert base == mod.Study._cache_fingerprint(study_full, [1, 2, 13])
    assert base != mod.Study._cache_fingerprint(study_full, [1, 2, 13, 509])
    # Active --pairs subset invalidates cache in both directions (full -> partial and partial -> full).
    fp_partial = mod.Study._cache_fingerprint(study_partial, [1, 2, 13])
    assert fp_partial != base
    assert mod.Study._cache_fingerprint(study_full, [1, 2, 13]) != fp_partial
    assert fp_partial["pairs"] == [(227, "NIS_370Z_10")]
    with mock.patch.object(D, "F_LIMIT", 0.22):
        assert mod.Study._cache_fingerprint(study_full, [1, 2, 13]) != base
    with mock.patch.object(D, "FEEL_DONOR_COUNT", 3):
        assert mod.Study._cache_fingerprint(study_full, [1, 2, 13]) != base
    with mock.patch.dict(D.RULES, {509: "M"}):
        assert mod.Study._cache_fingerprint(study_full, [1, 2, 13]) != base


def test_blind_vo3d_params_decoded_and_metadata():
    # Issue #903 item 6: all 67 previously blind VO3D parameters (plus p599) are decoded
    # statically from Driver.exe 1.04 and documented in vo3d.PARAMS.
    blind_67 = {
        14,
        38,
        39,
        138,
        310,
        313,
        349,
        350,
        351,
        375,
        410,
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
        512,
        513,
        527,
        528,
        532,
        540,
        542,
        546,
        547,
        561,
        *range(571, 596),
        598,
        600,
        601,
        604,
    }
    assert len(blind_67) == 67
    for pid in sorted(blind_67 | {599}):
        assert pid in H.PARAMS, f"p{pid} missing from vo3d.PARAMS"
        assert H.PARAMS[pid].evidence.startswith("S:"), f"p{pid} missing confirmed-static evidence"
    assert frozenset({310, 313, 410, 513}) == H.DEAD_PIDS
    assert (
        frozenset(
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
        == H.DONOR_QUIRK_PIDS
    )
    assert H.WHEEL_LATERAL_FLEX_SCALE == 0.5
    assert H.ENGINE_FIRE_DAMAGE_THRESHOLD == 0.9
    assert H.CAMERA_HEAD_SPEED_CURVE == 0.0
    assert H.DEAD_PIDS <= D.NOT_HANDLING
    decoded_cameras = {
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
        540,
        542,
        546,
        547,
        561,
        583,
        584,
        598,
        600,
        601,
    }
    assert decoded_cameras <= D.NOT_HANDLING


def test_decoded_vo3d_derivations_and_cleanups():
    # Issue #903 item 6: static derivations for p512 (engine mount), p591..593 (solid rear
    # axle), p595 (wheel lateral flex), DEAD_PIDS stripping, and DONOR_QUIRK_PIDS cleanup.
    from unittest import mock

    from dsfforza.build import host_select as HS

    car_long = _forza_car(42.0)
    car_long.engine_mounting = 1
    car_trans = _forza_car(42.0)
    car_trans.engine_mounting = 2
    car_unspec = _forza_car(42.0)
    car_unspec.engine_mounting = 0
    assert H.engine_rock_angle(car_long) == 0.0
    assert math.isclose(H.engine_rock_angle(car_trans), -math.pi / 2, rel_tol=1e-9)
    assert H.engine_rock_angle(car_unspec) is None

    # Legacy build_vo3d: strips DEAD_PIDS, sets p595=0.5, p512, and rear_solid_axle p591..593.
    host_base = {
        0: 1400.0,
        40: 700.0,
        298: 40.0,
        310: 35.0,
        313: -0.05,
        410: 1.1,
        512: -math.pi / 2,
        513: 5000.0,
        591: 1.0,
        592: 0.75,
        593: -0.1,
    }
    host = H.Host(200, H.VO3D(200, dict(host_base)), 2.6, 1.55, -0.35, 0.0)
    car_solid = _forza_car(42.0)
    car_solid.engine_mounting = 1
    car_solid.rear_solid_axle = True
    vo3d, _ = H.build_vo3d(host, car_solid)
    for dead in H.DEAD_PIDS:
        assert dead not in vo3d.params
    assert vo3d.params[512] == 0.0
    assert (vo3d.params[591], vo3d.params[592], vo3d.params[593]) == (0.0, -1.0, 0.0)
    assert vo3d.params[595] == 0.5

    # DSF-first pipeline: D.apply() on unrelated host vs family host vs same-model host.
    quirk_base = {
        0: 1400.0,
        18: 600.0,
        40: 700.0,
        42: 7000.0,
        160: 140.0,
        298: 40.0,
        310: 35.0,
        313: -0.05,
        345: 0.5,
        355: 0.01,
        358: 0.006,
        360: 0.33,
        361: 0.25,
        392: 2.6,
        410: 1.05,
        438: 1.0,
        443: 1.0,
        513: 5000.0,
        540: 90.0,
        591: 1.0,
        592: 0.75,
        593: -0.1,
        594: 0.0,  # bool false (tyre smoke disabled on non-car donor)
        600: 0.5,
    }
    stats = {"WeightMetric": "1400", "PowerMetric": "250", "TorqueMetric": "400", "Drivetrain": "RWD", "Year": "2010"}
    host_rec = {
        "id": 200,
        "params": dict(quirk_base),
        "stats": stats,
        "wheelbase": 2.6,
        "track": 1.55,
        "hub_y": -0.35,
        "axle_mid": 0.0,
        "wheels": 4,
        "category": "Sports",
        "model": "Test_Host_2010",
        "problems": [],
    }
    fleet = {200: host_rec}
    specs = D.Specs(1400.0, 250.0, 400.0, "RWD", 2010.0)
    car_trans_solid = _forza_car(42.0)
    car_trans_solid.engine_mounting = 2
    car_trans_solid.rear_solid_axle = True

    with (
        mock.patch.object(D, "load_fleet", return_value=fleet),
        mock.patch.object(H, "load_forza", return_value=car_trans_solid),
        mock.patch.object(D, "ranked_hosts", return_value=([200], set())),
        mock.patch.object(D, "specs_from_forza", return_value=specs),
        mock.patch.object(HS, "forza_info", return_value={"media": car_trans_solid.media}),
        mock.patch.object(HS, "survey", return_value=[{"id": 200}]),
        mock.patch.object(HS, "identity_score", return_value=(0, "")),
    ):
        out_unrel, rep_unrel = D.apply(dict(quirk_base), 200, car_trans_solid.media, [], log=lambda *_: None)
        # Dead params stripped, donor quirks restored to exe defaults and popped (including bool p594).
        for pid in H.DEAD_PIDS | H.DONOR_QUIRK_PIDS:
            assert pid not in out_unrel, f"p{pid} should be absent on unrelated host"
        assert math.isclose(out_unrel[512], -math.pi / 2, rel_tol=1e-6)
        assert (out_unrel[591], out_unrel[592], out_unrel[593]) == (0.0, -1.0, 0.0)
        assert out_unrel[595] == 0.5
        assert out_unrel[503] == 0.9 and out_unrel[561] == 0.0
        # p599 is always synced to p30 even when the host omitted p599 (e.g. 211 Diablo, 266 Desanne).
        assert math.isclose(out_unrel[599], out_unrel[30], rel_tol=1e-6)
        # Bool p594 change was logged in build() changes (not missed by float 1e-9 threshold).
        assert any(pid == 594 for pid, *_ in rep_unrel["changes"])

        # Already-solid-axle host keeps its authored p591 arm length.
        solid_base = {**quirk_base, 591: 1.0, 592: -1.0, 593: 0.0}
        out_solid_host, _ = D.apply(solid_base, 200, car_trans_solid.media, [], log=lambda *_: None)
        assert (out_solid_host[591], out_solid_host[592], out_solid_host[593]) == (1.0, -1.0, 0.0)

        # Unspecified engine_mounting (0) and rear_solid_axle=False preserve host p512/p591..593.
        with mock.patch.object(H, "load_forza", return_value=car_unspec):
            base_with_512 = {**quirk_base, 512: -math.pi / 2}
            out_keep, _ = D.apply(base_with_512, 200, car_unspec.media, [], log=lambda *_: None)
        assert math.isclose(out_keep[512], -math.pi / 2, rel_tol=1e-6)
        assert (out_keep[591], out_keep[592], out_keep[593]) == (1.0, 0.75, -0.1)

        # Family host preserves DONOR_QUIRK_PIDS, still applies p512/p591..593/p595 and strips DEAD_PIDS.
        with mock.patch.object(HS, "identity_score", return_value=(30, "family")):
            out_fam, _ = D.apply(dict(quirk_base), 200, car_trans_solid.media, [], log=lambda *_: None)
        for dead in H.DEAD_PIDS:
            assert dead not in out_fam
        assert out_fam[438] == 1.0 and out_fam[540] == 90.0 and out_fam[594] == 0.0 and out_fam[600] == 0.5
        assert math.isclose(out_fam[512], -math.pi / 2, rel_tol=1e-6)
        assert out_fam[592] == -1.0

        # Same-model host preserves DONOR_QUIRK_PIDS, p512, and p591..593, still strips DEAD_PIDS and sets p595.
        with mock.patch.object(D, "ranked_hosts", return_value=([200], {200})):
            out_same, _ = D.apply(dict(quirk_base), 200, car_trans_solid.media, [], log=lambda *_: None)
        for dead in H.DEAD_PIDS:
            assert dead not in out_same
        assert 512 not in out_same
        assert (out_same[591], out_same[592], out_same[593]) == (1.0, 0.75, -0.1)
        assert out_same[595] == 0.5
        assert out_same[438] == 1.0 and out_same[594] == 0.0


def test_read_car_reads_engine_mounting_and_rear_solid_axle():
    # Verify _read_car() reads EngineMountingDirection and SuspensionPhysicsTypeID when present
    # and falls back safely when absent (e.g. FH4/synthetic schemas).
    import sqlite3
    import tempfile
    from pathlib import Path

    def _make_db(path: Path, *, with_extra_cols: bool) -> None:
        con = sqlite3.connect(path)
        con.execute(
            "CREATE TABLE Data_Car ("
            "Id INT, MediaName TEXT, FrontTireWidthMM REAL, FrontTireAspect REAL, "
            "FrontWheelDiameterIN REAL, RearTireWidthMM REAL, RearTireAspect REAL, RearWheelDiameterIN REAL, "
            'SimPeakTorque REAL, SimPeakPower REAL, SimTopSpeed REAL, "TopSpeed-mph" REAL, '
            "SteerMaxAngle REAL, BodyAeroLongitudinalDrag REAL, GameDragScale REAL)"
        )
        con.execute(
            "INSERT INTO Data_Car VALUES (1, 'TEST_Car_99', 225, 45, 17, 245, 40, 17, 3.0, 2.0, 70, 155, 42, 0.3, 1)"
        )
        con.execute("CREATE TABLE List_UpgradeCarBody (Ordinal INT, IsStock INT, CarBodyID INT)")
        con.execute("INSERT INTO List_UpgradeCarBody VALUES (1, 1, 10)")
        con.execute(
            "CREATE TABLE Data_CarBody ("
            "Id INT, ModelWheelbase REAL, ModelFrontTrackOuter REAL, ModelRearTrackOuter REAL, "
            "PristineBoundingBoxMinX REAL, PristineBoundingBoxMinY REAL, PristineBoundingBoxMinZ REAL, "
            "PristineBoundingBoxMaxX REAL, PristineBoundingBoxMaxY REAL, PristineBoundingBoxMaxZ REAL)"
        )
        con.execute("INSERT INTO Data_CarBody VALUES (10, 2.6, 1.55, 1.56, -0.9, 0, -2.2, 0.9, 1.3, 2.2)")
        con.execute(
            "CREATE TABLE List_UpgradeCarBodyWeight ("
            "CarBodyId INT, IsStock INT, Mass REAL, CMBackFront REAL, CMHeight REAL, "
            "BlockDimX REAL, BlockDimY REAL, BlockDimZ REAL)"
        )
        con.execute("INSERT INTO List_UpgradeCarBodyWeight VALUES (10, 1, 1400, 0.52, 0.45, 1.8, 1.2, 4.3)")
        con.execute("CREATE TABLE List_UpgradeDrivetrain (Ordinal INT, IsStock INT, DrivetrainID INT)")
        con.execute("INSERT INTO List_UpgradeDrivetrain VALUES (1, 1, 20)")
        if with_extra_cols:
            con.execute("CREATE TABLE Data_Drivetrain (DrivetrainID INT, DrivetypeID INT, EngineMountingDirection INT)")
            con.execute("INSERT INTO Data_Drivetrain VALUES (20, 3, 2)")
        else:
            con.execute("CREATE TABLE Data_Drivetrain (DrivetrainID INT, DrivetypeID INT)")
            con.execute("INSERT INTO Data_Drivetrain VALUES (20, 3)")
        con.execute(
            "CREATE TABLE List_UpgradeDrivetrainTransmission ("
            "DrivetrainID INT, IsStock INT, FinalDriveRatio REAL, GearShiftTime REAL, NumGears INT, "
            "GearRatio0 REAL, GearRatio1 REAL, GearRatio2 REAL, GearRatio3 REAL, GearRatio4 REAL, "
            "GearRatio5 REAL, GearRatio6 REAL)"
        )
        con.execute(
            "INSERT INTO List_UpgradeDrivetrainTransmission VALUES (20, 1, 3.5, 0.2, 6, 3.4, 3.5, 2.2, 1.5, 1.1, 0.85, -1)"
        )
        con.execute(
            "CREATE TABLE List_UpgradeDrivetrainDifferential (DrivetrainID INT, IsStock INT, RearToqueSplit REAL)"
        )
        con.execute("INSERT INTO List_UpgradeDrivetrainDifferential VALUES (20, 1, 0.65)")
        con.execute("CREATE TABLE List_UpgradeEngine (Ordinal INT, IsStock INT, EngineID INT)")
        con.execute("INSERT INTO List_UpgradeEngine VALUES (1, 1, 30)")
        con.execute(
            "CREATE TABLE List_UpgradeEngineCamshaft ("
            "EngineID INT, IsStock INT, RedlineRPM REAL, TorqueCurveMaxRPM REAL, TorqueCurveFullThrottleID INT, StallRPM REAL)"
        )
        con.execute("INSERT INTO List_UpgradeEngineCamshaft VALUES (30, 1, 7000, 7000, 50, 800)")
        con.execute(
            "CREATE TABLE List_TorqueCurve ("
            "TorqueCurveID INT, NumTorqueValues INT, TorqueScale REAL, v0 REAL, v1 REAL, v2 REAL, v3 REAL)"
        )
        con.execute("INSERT INTO List_TorqueCurve VALUES (50, 4, 300, 0.7, 1.0, 0.85, -999)")
        con.execute(
            "CREATE TABLE List_UpgradeSpringDamper ("
            "Ordinal INT, IsStock INT, FrontSpringDamperPhysicsID INT, RearSpringDamperPhysicsID INT)"
        )
        con.execute("INSERT INTO List_UpgradeSpringDamper VALUES (1, 1, 40, 41)")
        if with_extra_cols:
            con.execute(
                "CREATE TABLE List_SpringDamperPhysics ("
                "SpringDamperPhysicsID INT, DefSpringRate REAL, SuspensionPhysicsTypeID INT)"
            )
            con.executemany("INSERT INTO List_SpringDamperPhysics VALUES (?, ?, ?)", [(40, 80.0, 2), (41, 90.0, 1)])
        else:
            con.execute("CREATE TABLE List_SpringDamperPhysics (SpringDamperPhysicsID INT, DefSpringRate REAL)")
            con.executemany("INSERT INTO List_SpringDamperPhysics VALUES (?, ?)", [(40, 80.0), (41, 90.0)])
        con.commit()
        con.close()

    with tempfile.TemporaryDirectory() as tmp:
        full_db = Path(tmp) / "full.slt"
        minimal_db = Path(tmp) / "minimal.slt"
        _make_db(full_db, with_extra_cols=True)
        _make_db(minimal_db, with_extra_cols=False)
        car_full = H.load_forza("TEST_Car_99", [full_db])
        car_min = H.load_forza("TEST_Car_99", [minimal_db])
    assert car_full.engine_mounting == 2 and car_full.rear_solid_axle is True
    assert car_min.engine_mounting == 0 and car_min.rear_solid_axle is False


def test_read_car_detects_solid_rear_axle_via_zero_bump_camber():
    # Issue #903: 5 Forza solid-axle cars leave SuspensionPhysicsTypeID=0 with
    # CamberChangeRatioCompression=0.0 (0 false positives across 855 FH1+FM4 rows).
    import sqlite3
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "zero_camber.slt"
        con = sqlite3.connect(db)
        con.execute(
            "CREATE TABLE Data_Car ("
            "Id INT, MediaName TEXT, FrontTireWidthMM REAL, FrontTireAspect REAL, "
            "FrontWheelDiameterIN REAL, RearTireWidthMM REAL, RearTireAspect REAL, RearWheelDiameterIN REAL, "
            'SimPeakTorque REAL, SimPeakPower REAL, SimTopSpeed REAL, "TopSpeed-mph" REAL, '
            "SteerMaxAngle REAL, BodyAeroLongitudinalDrag REAL, GameDragScale REAL)"
        )
        con.executemany(
            "INSERT INTO Data_Car VALUES (?, ?, 225, 45, 17, 245, 40, 17, 3.0, 2.0, 70, 155, 42, 0.3, 1)",
            [(1, "TEST_SolidZero_77"), (2, "TEST_IRS_10")],
        )
        con.execute("CREATE TABLE List_UpgradeCarBody (Ordinal INT, IsStock INT, CarBodyID INT)")
        con.executemany("INSERT INTO List_UpgradeCarBody VALUES (?, 1, 10)", [(1,), (2,)])
        con.execute(
            "CREATE TABLE Data_CarBody ("
            "Id INT, ModelWheelbase REAL, ModelFrontTrackOuter REAL, ModelRearTrackOuter REAL, "
            "PristineBoundingBoxMinX REAL, PristineBoundingBoxMinY REAL, PristineBoundingBoxMinZ REAL, "
            "PristineBoundingBoxMaxX REAL, PristineBoundingBoxMaxY REAL, PristineBoundingBoxMaxZ REAL)"
        )
        con.execute("INSERT INTO Data_CarBody VALUES (10, 2.6, 1.55, 1.56, -0.9, 0, -2.2, 0.9, 1.3, 2.2)")
        con.execute(
            "CREATE TABLE List_UpgradeCarBodyWeight ("
            "CarBodyId INT, IsStock INT, Mass REAL, CMBackFront REAL, CMHeight REAL, "
            "BlockDimX REAL, BlockDimY REAL, BlockDimZ REAL)"
        )
        con.execute("INSERT INTO List_UpgradeCarBodyWeight VALUES (10, 1, 1400, 0.52, 0.45, 1.8, 1.2, 4.3)")
        con.execute("CREATE TABLE List_UpgradeDrivetrain (Ordinal INT, IsStock INT, DrivetrainID INT)")
        con.executemany("INSERT INTO List_UpgradeDrivetrain VALUES (?, 1, 20)", [(1,), (2,)])
        con.execute("CREATE TABLE Data_Drivetrain (DrivetrainID INT, DrivetypeID INT, EngineMountingDirection INT)")
        con.execute("INSERT INTO Data_Drivetrain VALUES (20, 2, 1)")
        con.execute(
            "CREATE TABLE List_UpgradeDrivetrainTransmission ("
            "DrivetrainID INT, IsStock INT, FinalDriveRatio REAL, GearShiftTime REAL, NumGears INT, "
            "GearRatio0 REAL, GearRatio1 REAL, GearRatio2 REAL, GearRatio3 REAL, GearRatio4 REAL, "
            "GearRatio5 REAL, GearRatio6 REAL)"
        )
        con.execute(
            "INSERT INTO List_UpgradeDrivetrainTransmission VALUES (20, 1, 3.5, 0.2, 6, -3.4, 3.5, 2.2, 1.5, 1.1, 0.85, -1)"
        )
        con.execute(
            "CREATE TABLE List_UpgradeDrivetrainDifferential (DrivetrainID INT, IsStock INT, RearToqueSplit REAL)"
        )
        con.execute("INSERT INTO List_UpgradeDrivetrainDifferential VALUES (20, 1, 1.0)")
        con.execute("CREATE TABLE List_UpgradeEngine (Ordinal INT, IsStock INT, EngineID INT)")
        con.executemany("INSERT INTO List_UpgradeEngine VALUES (?, 1, 30)", [(1,), (2,)])
        con.execute(
            "CREATE TABLE List_UpgradeEngineCamshaft ("
            "EngineID INT, IsStock INT, RedlineRPM REAL, TorqueCurveMaxRPM REAL, TorqueCurveFullThrottleID INT, StallRPM REAL)"
        )
        con.execute("INSERT INTO List_UpgradeEngineCamshaft VALUES (30, 1, 7000, 7000, 50, 800)")
        con.execute(
            "CREATE TABLE List_TorqueCurve ("
            "TorqueCurveID INT, NumTorqueValues INT, TorqueScale REAL, v0 REAL, v1 REAL, v2 REAL, v3 REAL)"
        )
        con.execute("INSERT INTO List_TorqueCurve VALUES (50, 4, 300, 0.7, 1.0, 0.85, -999)")
        con.execute(
            "CREATE TABLE List_UpgradeSpringDamper ("
            "Ordinal INT, IsStock INT, FrontSpringDamperPhysicsID INT, RearSpringDamperPhysicsID INT)"
        )
        con.executemany("INSERT INTO List_UpgradeSpringDamper VALUES (?, 1, 40, ?)", [(1, 41), (2, 42)])
        con.execute(
            "CREATE TABLE List_SpringDamperPhysics ("
            "SpringDamperPhysicsID INT, DefSpringRate REAL, SuspensionPhysicsTypeID INT, CamberChangeRatioCompression REAL)"
        )
        con.executemany(
            "INSERT INTO List_SpringDamperPhysics VALUES (?, ?, ?, ?)",
            [(40, 80.0, 0, 0.125), (41, 90.0, 0, 0.0), (42, 90.0, 0, 0.125)],
        )
        con.commit()
        con.close()
        solid_car = H.load_forza("TEST_SolidZero_77", [db])
        irs_car = H.load_forza("TEST_IRS_10", [db])
    assert solid_car.rear_solid_axle is True
    assert irs_car.rear_solid_axle is False


def test_decoded_rear_cameras_and_chase_pivot_helpers():
    # Issue #903: confirmed-static FUN_005CCEA0 (bonnet rear), FUN_005B6420 (cockpit rear),
    # and FUN_005B0400 (chase pivot Y = p30) helpers in vehicle_cameras.py.
    from dsfforza.convert import vehicle_cameras as vc

    ground = -0.73
    rear_cam = (0.0, 0.56, -1.25)
    b_params = vc.bonnet_rear_params(rear_cam, ground)
    assert math.isclose(b_params[546], 0.56 - 0.30 - ground, rel_tol=1e-9)
    assert b_params[547] == -1.25
    blob = vc.patch_vo3d(H.VO3D(304, {0: 1500.0}).build(), b_params)
    got_rear = vc.bonnet_rear_camera(blob, ground)
    assert max(abs(a - b) for a, b in zip(got_rear, rear_cam)) < 1e-6

    c_params = vc.cockpit_rear_params(eye_y=0.48, rear_z=-0.76, look_y=0.35)
    assert c_params == {451: 0.0, 452: 0.48, 453: 0.76, 454: 0.0, 455: 0.35, 456: 10.0}
    c_blob = vc.patch_vo3d(H.VO3D(304, {0: 1500.0}).build(), c_params)
    eye, target = vc.cockpit_rear_camera(c_blob)
    assert max(abs(a - b) for a, b in zip(eye, (0.0, 0.48, -0.76))) < 1e-6
    assert max(abs(a - b) for a, b in zip(target, (0.0, 0.35, -10.0))) < 1e-6

    assert vc.cockpit_rear_vertical_from_head({}) == {}
    assert vc.cockpit_rear_vertical_from_head({431: 0.42, 434: 0.36}) == {452: 0.42, 455: 0.36}
    assert vc.cockpit_rear_vertical_from_head({431: 0.42}) == {452: 0.42, 455: 0.42}
    assert vc.chase_pivot_y_for_cog(-0.12) == -0.12


def test_host_free_synthesize_vo3d_decouples_from_template():
    # Issue #903: synthesize_vo3d starts from FUN_0088AC20 defaults with zero dependency on
    # any UPVH template VO3D, uses the car's own hub_y/axle_mid, preserves forza_overlays,
    # aligns cockpit look-back Y to p431/p434, drops dead/quirk/unused-gear entries, and
    # produces identical results regardless of any template host.
    from unittest import mock

    from dsfforza.build import host_select as HS

    car = _forza_car(42.0)
    car.gears = [3.5, 2.2, 1.5, 1.1, 0.85]  # 5-speed: p281 must be omitted
    car.engine_mounting = 2
    car.rear_solid_axle = True

    fleet = {}
    for i, (w, kw, tq, yr, p302, p453, p527, p574, p585) in enumerate(
        (
            (1350.0, 210.0, 340.0, 2009.0, 5.5, 0.72, 0.24, 0.25, 0.07),
            (1420.0, 230.0, 370.0, 2010.0, 5.7, 0.76, 0.25, 0.25, 0.07),
            (1480.0, 250.0, 400.0, 2011.0, 5.8, 0.80, 0.26, 0.25, 0.07),
            (1550.0, 270.0, 430.0, 2008.0, 6.0, 0.84, 0.25, 0.20, 0.08),
            (1300.0, 190.0, 310.0, 2007.0, 5.4, 0.68, 0.23, 0.15, 0.05),
            (1700.0, 300.0, 480.0, 2010.0, 6.2, 0.90, 0.27, 0.25, 0.07),
        ),
        start=200,
    ):
        # Put dead & single-host quirk entries on catalog anchor 200 to verify they never leak!
        extra = (
            {187: 30.0, 310: 35.0, 410: 1.1, 451: -0.32, 469: 56000.0, 594: 0.0, 597: -1.0, 606: 15.0}
            if i == 200
            else {}
        )
        fleet[i] = {
            "id": i,
            "params": {
                0: w,
                1: 2600.0,
                2: 2900.0,
                13: 9.0,
                14: 0.005,
                18: 620.0,
                30: -0.10,
                32: 0.10,
                38: 1.30,
                40: 650.0,
                42: 7000.0,
                160: 145.0,
                183: 0.95,
                184: 0.85,
                185: 0.85,
                186: 0.99,
                275: -0.30,
                276: 0.35,
                277: 0.55,
                278: 0.75,
                279: 1.00,
                280: 1.25,
                281: 1.50,
                282: 6.0,
                298: 40.0,
                301: 1.20,
                302: p302,
                304: 0.42,
                345: 0.50,
                355: 0.009,
                356: 0.01,
                358: 0.006,
                360: 0.33,
                361: 0.25,
                366: 0.20,
                367: 8500.0,
                368: 920.0,
                369: 9000.0,
                371: 0.0,
                392: 2.6,
                453: p453,
                492: 0.30,
                502: -2.0,
                503: 0.90,
                504: 0.70,
                505: 1.10,
                509: 0.02,
                522: 0.65,
                523: 0.75,
                524: 0.50,
                527: p527,
                528: 0.38,
                532: 0.03,
                542: 0.175,
                546: 0.95,
                547: -1.20,
                561: 0.0,
                574: p574,
                580: -p574,
                583: 0.20,
                584: 35.0,
                585: p585,
                588: 1.0,
                589: 0.5,
                591: 1.0,
                592: 0.25,
                595: 0.5,
                598: 0.10,
                599: -0.10,
                **extra,
            },
            "stats": {
                "WeightMetric": str(w),
                "PowerMetric": str(kw),
                "TorqueMetric": str(tq),
                "Drivetrain": "RWD",
                "Year": str(int(yr)),
            },
            "wheelbase": 2.6,
            "track": 1.55,
            "hub_y": -0.35,
            "axle_mid": 0.05,
            "wheels": 4,
            "category": "Sports",
            "model": f"Catalog_{i}",
            "problems": [],
        }

    specs = D.Specs(1400.0, 240.0, 400.0, "RWD", 2010.0)
    overlays = {431: 0.44, 432: 0.12, 434: 0.38, 536: 0.88, 537: 0.82, 538: 0.02, 559: -0.04, 596: 0.0, 605: 180.0}
    with (
        mock.patch.object(H, "load_forza", return_value=car),
        mock.patch.object(D, "ranked_hosts", return_value=([200, 201, 202, 203, 204, 205], set())),
        mock.patch.object(D, "specs_from_forza", return_value=specs),
        mock.patch.object(HS, "forza_info", return_value={"media": car.media}),
        mock.patch.object(HS, "survey", return_value=[{"id": i} for i in fleet]),
        mock.patch.object(HS, "identity_score", return_value=(0, "")),
    ):
        out, rep = D.synthesize_vo3d(
            car.media,
            [],
            hub_y=-0.42,
            axle_mid=-0.08,
            forza_overlays=overlays,
            fleet=fleet,
            log=lambda *_: None,
        )

    assert rep["source"] == "dsf-synth" and rep["catalog_ref"] == 200 and not rep["same_model"]
    # CoG uses the car's own hub_y (-0.42) & axle_mid (-0.08), NOT catalog anchor's (-0.35, +0.05).
    want_cy = -0.42 + car.cm_height - car.drive_radius + D.COG_HEIGHT_OFFSET
    want_cz = -0.08 + (car.front_weight - 0.5) * car.wheelbase
    assert math.isclose(out[30], want_cy, rel_tol=1e-6)
    assert math.isclose(out[599], want_cy, rel_tol=1e-6)
    assert math.isclose(out[32], want_cz, rel_tol=1e-6)
    # 5-speed gearbox omits stale gear_6 p281.
    assert out[282] == 5.0 and 281 not in out
    # Decoded Forza & universal constants applied.
    assert math.isclose(out[512], -math.pi / 2, rel_tol=1e-6)
    assert out[592] == -1.0 and 591 not in out and 593 not in out  # 0.0 equals exe_default, pruned cleanly
    assert out[503] == 0.9 and out[561] == 0.0 and out[595] == 0.5
    # Overlays preserved & cockpit look-back Y aligned to p431/p434.
    assert out[431] == 0.44 and out[434] == 0.38 and out[536] == 0.88 and out[605] == 180.0
    assert out[452] == 0.44 and out[455] == 0.38
    # Dead IDs and single-host quirks from catalog anchor 200 never leak!
    for bad in H.DEAD_PIDS | {187, 451, 469, 594, 597, 606}:
        assert bad not in out, f"leaked p{bad}"
    # Coherent non-handling groups populated from 5-neighbor medoid.
    assert 5.4 <= out[302] <= 6.0 and out[574] == -out[580] and out[585] > 0 and out[38] == 1.30
    # Valid VO3D binary round-trip.
    rt = H.VO3D.parse(H.VO3D(304, out).build())
    assert set(rt.params) == set(out)


def test_synthesize_vo3d_cockpit_rear_look_right_bonnet_fallback_and_same_model_shift():
    # Follow-ups from PR #1116 + --host-free integration (#903):
    # - SYNTH_NON_HANDLING_SETS includes (452, 453, 455), 458, and (535, 536, 537).
    # - Without forza_overlays (--no-cockpit / standalone synth), 452/453/455, 458, and
    #   535/536/537 come from the 5-neighbor catalog medoid instead of exe defaults (0.80 m).
    # - With same_model=True and shifted hub_y (e.g. MP4-12C on template 266), p452/p455
    #   track hub_y (or align to forza_overlays[431/434] when Forza cockpit ran).
    from unittest import mock

    from dsfforza.build import host_select as HS

    assert D.SYNTH_NON_HANDLING_SETS["cockpit_rear_z"] == (452, 453, 455)
    assert 458 in D.SYNTH_NON_HANDLING_SETS["cockpit_look"]
    assert D.SYNTH_NON_HANDLING_SETS["bonnet_pos"] == (535, 536, 537)

    car = _forza_car(42.0)
    fleet = {}
    for i, (w, p452, p453, p455, p458, p536, p537) in enumerate(
        (
            (1350.0, 0.42, 0.72, 0.30, 35.0, 0.76, 0.20),
            (1420.0, 0.44, 0.76, 0.32, 35.0, 0.78, 0.22),
            (1480.0, 0.46, 0.80, 0.34, 35.0, 0.80, 0.24),
            (1550.0, 0.48, 0.84, 0.36, 40.0, 0.82, 0.26),
            (1300.0, 0.40, 0.68, 0.28, 30.0, 0.74, 0.18),
        ),
        start=210,
    ):
        fleet[i] = {
            "id": i,
            "params": {
                0: w,
                1: 2600.0,
                2: 2900.0,
                13: 9.0,
                18: 620.0,
                30: -0.10,
                32: 0.10,
                40: 650.0,
                42: 7000.0,
                160: 145.0,
                275: -0.30,
                276: 0.35,
                277: 0.55,
                278: 0.75,
                279: 1.00,
                280: 1.25,
                281: 1.50,
                282: 6.0,
                298: 40.0,
                301: 1.05,  # intentionally equal to exe_default to verify _KEEP_EXPLICIT_PIDS
                302: 5.7,
                304: 0.2,  # intentionally equal to exe_default
                345: 0.50,
                355: 0.009,
                356: 0.01,
                358: 0.006,
                360: 0.33,
                361: 0.25,
                366: 0.20,
                367: 8500.0,
                368: 920.0,
                369: 9000.0,
                371: 0.0,
                392: 2.6,
                452: p452,
                453: p453,
                455: p455,
                458: p458,
                505: 1.10,
                509: 0.02,
                536: p536,
                537: p537,
                542: 0.175,
                583: 0.20,
                584: 35.0,
                595: 0.5,
                599: -0.10,
            },
            "stats": {
                "WeightMetric": str(w),
                "PowerMetric": "230",
                "TorqueMetric": "370",
                "Drivetrain": "RWD",
                "Year": "2010",
            },
            "wheelbase": 2.6,
            "track": 1.55,
            "hub_y": -0.01,
            "axle_mid": 0.01,
            "wheels": 4,
            "category": "Sports",
            "model": f"Catalog_{i}",
            "problems": [],
        }

    specs = D.Specs(1400.0, 230.0, 370.0, "RWD", 2010.0)
    with (
        mock.patch.object(H, "load_forza", return_value=car),
        mock.patch.object(D, "ranked_hosts", return_value=([210, 211, 212, 213, 214], set())),
        mock.patch.object(D, "specs_from_forza", return_value=specs),
        mock.patch.object(HS, "forza_info", return_value={"media": car.media}),
        mock.patch.object(HS, "survey", return_value=[{"id": i} for i in fleet]),
        mock.patch.object(HS, "identity_score", return_value=(0, "")),
    ):
        # 1. Standalone / --no-cockpit (no forza_overlays): 452/453/455, 458, 536/537 from medoid.
        out_no_ov, _ = D.synthesize_vo3d(
            car.media, [], hub_y=-0.40, axle_mid=0.11, forza_overlays=None, fleet=fleet, log=lambda *_: None
        )
    assert math.isclose(out_no_ov[452], 0.44, rel_tol=1e-6)
    assert math.isclose(out_no_ov[453], 0.76, rel_tol=1e-6)
    assert math.isclose(out_no_ov[455], 0.32, rel_tol=1e-6)
    assert math.isclose(out_no_ov[458], 35.0, rel_tol=1e-6)
    assert math.isclose(out_no_ov[536], 0.78, rel_tol=1e-6)
    assert math.isclose(out_no_ov[537], 0.22, rel_tol=1e-6)
    # 301/304 stay explicit even when equal to FUN_0088AC20 defaults so settle_wheels shifts them.
    assert 301 in out_no_ov and 304 in out_no_ov

    # 2. Same-model car on template 266 (hub_y shifted by -0.39 m, like MP4-12C):
    with (
        mock.patch.object(H, "load_forza", return_value=car),
        mock.patch.object(D, "ranked_hosts", return_value=([210, 211, 212, 213, 214], {210})),
        mock.patch.object(D, "specs_from_forza", return_value=specs),
        mock.patch.object(HS, "forza_info", return_value={"media": car.media}),
        mock.patch.object(HS, "survey", return_value=[{"id": i} for i in fleet]),
        mock.patch.object(HS, "identity_score", return_value=(60, "same")),
    ):
        out_sm_no_ov, rep_sm = D.synthesize_vo3d(
            car.media, [], hub_y=-0.40, axle_mid=0.11, forza_overlays=None, fleet=fleet, log=lambda *_: None
        )
        out_sm_ov, _ = D.synthesize_vo3d(
            car.media,
            [],
            hub_y=-0.40,
            axle_mid=0.11,
            forza_overlays={431: 0.23, 434: 0.20, 536: 0.90, 537: 0.85},
            fleet=fleet,
            log=lambda *_: None,
        )
    assert rep_sm["same_model"] is True
    # Without cockpit overlays, p452/p455 shift by dy_hub (-0.39 m) and p453 by -dz_mid (-0.10 m).
    assert math.isclose(out_sm_no_ov[452], 0.42 - 0.39, rel_tol=1e-6)
    assert math.isclose(out_sm_no_ov[455], 0.30 - 0.39, rel_tol=1e-6)
    assert math.isclose(out_sm_no_ov[453], 0.72 - 0.10, rel_tol=1e-6)
    # With Forza cockpit overlays, p452/p455 align directly to p431/p434 and p536 stays explicit.
    assert math.isclose(out_sm_ov[452], 0.23, rel_tol=1e-6)
    assert math.isclose(out_sm_ov[455], 0.20, rel_tol=1e-6)
    assert 536 in out_sm_ov and math.isclose(out_sm_ov[536], 0.90, rel_tol=1e-6)


def test_port_car_host_free_extract_overlays_and_apply_handling():
    # Issue #903: verify port_car._extract_forza_overlays and apply_handling(..., host_free=True)
    # preserve Forza cockpit + grip + gauge + windscreen bonnet overlays without leaking template
    # 266 bonnet/quirk entries when no windscreen or cockpit ran.
    from pathlib import Path
    from unittest import mock

    from dsfforza.build import port_car
    from dsfforza.formats.chnk import Entry

    base_params = {
        0: 1700.0,
        87: 0.08,
        95: 0.175,
        430: 0.01,
        431: 0.44,
        432: 0.12,
        433: 0.0,
        434: 0.38,
        435: -10.0,
        535: 0.0,
        536: 0.94,
        537: 0.94,
        538: 0.0,
        559: 0.0,
        605: 180.0,
        606: 15.0,
    }
    ov_full = port_car._extract_forza_overlays(
        base_params, {"cockpit": {"eye": [0, 0.44, -0.12]}, "bonnet_camera": {"vo3d": {"536": 0.94}}}
    )
    assert set(ov_full) == {87, 95, 430, 431, 432, 433, 434, 435, 535, 536, 537, 538, 559, 605, 606}
    assert 0 not in ov_full

    # Open-top car without windscreen and without cockpit: drops template 535..537 and p606 quirk.
    ov_open = port_car._extract_forza_overlays(base_params, {"bonnet_camera": {"kept": "no glassF section"}})
    assert 535 not in ov_open and 536 not in ov_open and 537 not in ov_open and 606 not in ov_open
    assert ov_open[431] == 0.44 and ov_open[605] == 180.0

    # End-to-end apply_handling(..., host_free=True) wires hub_geometry + overlays -> synthesize_vo3d.
    vo3d_e = Entry("VO3D", 0, 0, 1, 2, None, payload=H.VO3D(304, base_params).build())
    upvh_e = Entry("UPVH", 0, 0, 1, 2, None, payload=b"upvh")
    full = Entry("VEHC", 0, 0, 1, 2, "TEST", children=[Entry("NONR", 0, 0, 1, 2, None, children=[vo3d_e, upvh_e])])
    captured = {}

    def fake_synth(media, dbs, *, hub_y, axle_mid, forza_overlays, log, fh4):
        _ = (dbs, log)
        captured.update({"media": media, "hub_y": hub_y, "axle_mid": axle_mid, "overlays": forza_overlays, "fh4": fh4})
        return {0: 1400.0, 30: -0.15, 599: -0.15, **forza_overlays}, {"source": "dsf-synth", "catalog_ref": 227}

    car = _forza_car(42.0)
    with (
        mock.patch.object(H, "load_forza", return_value=car),
        mock.patch.object(H, "hub_geometry", return_value=(2.6, 1.55, -0.3984, 0.1148)),
        mock.patch.object(D, "synthesize_vo3d", side_effect=fake_synth),
    ):
        rep = port_car.apply_handling(
            None,
            full,
            304,
            "NIS_370Z_10",
            Path("fake.slt"),
            lambda *_: None,
            host=266,
            mode="dsf",
            host_free=True,
            report={"cockpit": {}, "bonnet_camera": {"vo3d": {"536": 0.94}}},
        )
    assert rep["source"] == "dsf-synth"
    assert captured["hub_y"] == -0.3984 and captured["axle_mid"] == 0.1148
    assert math.isclose(captured["overlays"][87], 0.08, rel_tol=1e-6)
    assert math.isclose(captured["overlays"][95], 0.175, rel_tol=1e-6)
    assert math.isclose(captured["overlays"][431], 0.44, rel_tol=1e-6)
    assert math.isclose(captured["overlays"][536], 0.94, rel_tol=1e-6)
    out_vo3d = H.VO3D.parse(vo3d_e.payload)
    assert out_vo3d.spool_id == 304 and math.isclose(out_vo3d.params[0], 1400.0, rel_tol=1e-6)
    assert math.isclose(out_vo3d.params[431], 0.44, rel_tol=1e-6)
