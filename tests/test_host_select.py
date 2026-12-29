"""Checks for src/dsfforza/build/host_select.py that need no game files.

uv run python tests/test_host_select.py     # or: uv run python -m tests host_select
"""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from dsfforza.build import forza_roster
from dsfforza.build import host_select as hs


def _host(model, picture, year, body, wheelbase, length):
    return {
        "model": model,
        "body": body,
        "wheelbase": wheelbase,
        "length": length,
        "stats": {"Picture1": picture, "Year": year},
    }


def _car(media, make, model, year, body, wheelbase, length):
    return hs.ForzaInfo(
        media,
        "FH1",
        year,
        make,
        model,
        hs.Engine(8, "V", "na", 200.0),
        "RWD",
        body,
        4,
        2000.0,
        wheelbase,
        1.8,
        length,
        1.8,
    )


# Vanilla hosts and Forza cars as the survey and gamedb.slt give them.
SAVANA = _host("GMC_Savana_2005", "gmc_savana_news_van", 2005, "van", 3.4323, 5.706)
CHARGER = _host("Dodge_Charger_SRT_8_2009_civ", "dodge_charger_srt8", 2009, "sedan", 3.0481, 5.087)
F350 = _host("Ford_F350_SuperDuty_2008", "ford_f350_super_duty", 2008, "pickup", 4.0501, 6.284)
Q7 = _host("Audi_Q7_2010", "audi_q7", 2010, "suv", 2.9911, 5.076)
EXPRESS = _car("CHE_Express2500Cargo_05", "chevrolet", "express2500cargo", 2005, "van", 3.429, 5.741)


def test_badge_twin_and_same_model():
    assert "badge twin" in hs.same_vehicle(SAVANA, EXPRESS)
    f350 = _car("FOR_F350SuperDuty_08", "ford", "f350superduty", 2008, "pickup", 4.010, 6.326)
    assert "same model" in hs.same_vehicle(F350, f350)


def test_platform_mates_and_other_cars_are_not_the_same_vehicle():
    # 300C on the Charger: one platform and wheelbase, different body length and cabin.
    c300 = _car("CHR_300C_08", "chrysler", "300c", 2008, "sedan", 3.048, 5.162)
    assert hs.same_vehicle(CHARGER, c300) is None
    durango = _car("DOD_Durango_99", "dodge", "durango", 1999, "suv", 2.893, 5.151)
    assert hs.same_vehicle(Q7, durango) is None
    # Same twin, other generation or other body class.
    assert hs.same_vehicle(SAVANA, _car("x", "chevrolet", "express", 1996, "van", 3.429, 5.741)) is None
    assert hs.same_vehicle(SAVANA, _car("x", "chevrolet", "express", 2005, "pickup", 3.429, 5.741)) is None


def test_door_count_from_carbin_parts():
    # Measured on the cars (LOD 1, z from the wheelbase midpoint backwards): left panes,
    # body panels behind the front door glass, door handle centres; issue #208.
    wrx_04 = (
        [(-0.54, 0.31), (0.29, 1.02)],
        [(0.21, 0.92, 0.09, 0.37), (0.21, 1.16, 0.37, 0.69)],
        [(0.03, 0.66), (0.96, 0.7)],
    )
    # The rear-door pane starts where the front one ends; the first rule merged them (2 doors).
    assert hs.door_count(*wrx_04, 2.54, "sedan") == 4
    rover = ([(-0.42, 0.46), (0.52, 1.32), (1.31, 2.13)], [(0.37, 1.36, 0.45, 0.84)], [(0.2, 0.84), (1.17, 0.86)])
    assert hs.door_count(*rover, 2.90, "suv") == 4  # front glass ends 0.46 m back, on a 2.90 m wheelbase
    clio = ([(-0.63, 0.34), (0.43, 1.16)], [(0.31, 1.58, 0.13, 1.27)], [(0.24, 0.64)])
    assert hs.door_count(*clio, 2.59, "hatch") == 2  # rear quarter past the rear axle
    gti_vr6 = ([(-0.59, 0.37), (0.49, 1.29)], [(0.40, 1.23, 0.42, 0.82)], [(0.26, 0.65)])
    assert hs.door_count(*gti_vr6, 2.47, "hatch") is None  # quarter split at the arch, no handle on it
    p308 = ([(-0.86, 0.22), (0.32, 1.10)], [(0.14, 1.20, 0.12, 1.26)], [(-0.02, 0.67), (0.96, 0.75)])
    assert hs.door_count(*p308, 2.54, "hatch") == 4
    assert hs.door_count(*p308, 2.54, "coupe") is None  # 2-door bodies never get 4
    fiesta = ([(-0.83, -0.69), (-0.62, 0.49), (0.57, 1.23)], [(0.32, 1.61, 0.13, 1.08)], [(0.26, 0.71)])
    assert hs.door_count(*fiesta, 2.50, "hatch") == 2  # vent pane ahead of the door glass


def test_door_count_c_pillar_handles_and_controls():
    # Vertical hidden C-pillar rear door handles on 5-door hatchbacks (issue #1363),
    # measured at LOD 1 (z from wheelbase midpoint backwards): panes, panels, horizontal
    # handles, vertical C-pillar trim handles, side-glass vertical band glass_y.
    ds4 = (
        [(-0.797, -0.559), (-0.590, 0.234), (0.294, 1.069)],
        [(0.122, 1.034, 0.245, 0.822)],
        [(-0.011, 0.642)],
    )
    # DS4's upper C-pillar handle sweeps +0.115 m aft of the lower door skin's wheel-arch cutout.
    assert hs.door_count(*ds4, 2.611, "hatch", pillar_handles=[(1.149, 0.983)], glass_y=(0.782, 1.185)) == 4
    assert hs.door_count(*ds4, 2.611, "hatch") is None  # without pillar handle evidence
    # A pillar handle outside the side-window vertical band (e.g. lower wheel-arch trim) does not match.
    assert hs.door_count(*ds4, 2.611, "hatch", pillar_handles=[(1.000, 0.450)], glass_y=(0.782, 1.185)) is None

    spark = (
        [(-0.700, -0.522), (-0.532, 0.266), (0.386, 0.940)],
        [(0.239, 1.198, 0.125, 1.270)],
        [(0.063, 0.664)],
    )
    assert hs.door_count(*spark, 2.375, "hatch", pillar_handles=[(1.035, 1.056)], glass_y=(0.757, 1.226)) == 4

    leon_10 = (
        [(-0.974, 0.212), (0.314, 1.257)],
        [(0.206, 1.167, 0.114, 0.880)],
        [(0.083, 0.694)],
    )
    assert hs.door_count(*leon_10, 2.578, "hatch", pillar_handles=[(1.151, 1.006)], glass_y=(0.761, 1.177)) == 4

    # FH4 2015 Honda Civic Type R (5-door hatch, vertical C-pillar handle, single left glassLF pane).
    civic_15 = (
        [(-0.700, 0.279)],
        [(0.223, 1.202, 0.109, 0.895)],
        [],
    )
    assert hs.door_count(*civic_15, 2.594, "hatch", pillar_handles=[(1.095, 0.975)], glass_y=(0.744, 1.160)) == 4

    # 3-door controls: VW Golf GTI VR6 (split quarter at wheel arch, no C-pillar handle) and
    # Hyundai Veloster (asymmetric 3-door, 1 long left door, front glass past 0.175 * wheelbase).
    gti_vr6 = ([(-0.589, 0.370), (0.492, 1.285)], [(0.399, 1.235, 0.422, 0.819)], [(0.264, 0.651)])
    assert hs.door_count(*gti_vr6, 2.474, "hatch", pillar_handles=[], glass_y=(0.743, 1.163)) is None
    veloster = ([(-0.553, 0.485), (0.589, 1.103)], [(-0.250, 1.759, 0.126, 1.186)], [(0.328, 0.633)])
    assert hs.door_count(*veloster, 2.651, "hatch", pillar_handles=[(1.10, 0.95)], glass_y=(0.789, 1.109)) == 2


def test_fh4_rear_doors_require_both_rigid_meshes_and_rotating_tracks():
    import numpy as np
    from tests.test_fh4_doors import _part

    from dsfforza.convert import fh4, fh4_doors

    # Use the scene reader's binding proof. The skeleton alone may have a
    # spare bone (355), or the car may have only a right rear door (Veloster).
    left, right = [
        _part("Doors", "door" + side.lower(), "carpaint_standard", bone="boneDoor" + side) for side in ("LR", "RR")
    ]
    track = mock.Mock()
    track.orientation.sample.side_effect = lambda t: np.array([0, t, 0, 1 - t])

    def doors(parts):
        bindings = fh4_doors.door_bindings(parts, set(), object())
        scene = SimpleNamespace(door_bones=frozenset(bindings), cockpit=[])
        car = SimpleNamespace(scene=scene)
        return hs.forza_info("ALF_Giulia_16", {}, "FH4", car=car)

    with mock.patch.object(fh4, "motion", return_value=(1.0, track, None)):
        info = doors([left, right])
        assert info.doors == 4 and "opening clips" in info.notes[0]
        assert doors([right]).doors == 2
        with mock.patch.object(left[1], "meshes", []):
            assert doors([left, right]).doors == 2
        track.orientation.sample.side_effect = lambda t: np.array([0, 0, 0, 1 - 2 * t])
        assert doors([left, right]).doors == 2  # q and -q are the same orientation


def test_fh4_rear_doors_override_glass_only_for_fh4():
    scene = SimpleNamespace(door_bones=frozenset({"boneDoorLR", "boneDoorRR"}), cockpit=[])
    car = SimpleNamespace(scene=scene)
    media = "ZZZ_Test_08"
    with tempfile.TemporaryDirectory() as folder, mock.patch.object(hs, "_carbin_doors_from_car", return_value=2):
        db = _gamedb(Path(folder) / "gamedb.slt", media)
        for game, expected in (("FH4", 4), ("FM4", 2), ("FH1", 2)):
            info = hs.forza_info(media, {game: db}, game, car=car)
            assert info.doors == expected
        scene.door_bones = frozenset({"boneDoorLF", "boneDoorRF"})
        assert hs.forza_info(media, {"FH4": db}, "FH4", car=car).doors == 2


def test_fh4_rear_doors_exclude_cargo_leaves():
    from dsfforza.convert import fh4_glass

    scene = SimpleNamespace(door_bones=frozenset({"boneDoorLR", "boneDoorRR"}), cockpit=[])
    car = SimpleNamespace(scene=scene)
    dims = SimpleNamespace(mid_z=0.0, wheelbase=2.14)
    assert hs.forza_info("FOR_Transit_65", {}, "FH4", car=car, dims=dims).doors is None
    # Mini Traveller rear glass pivots 1.562 m aft, behind the rear axle at 1.07 m.
    transform = ((1, 0, 0, 0), (0, 1, 0, 0), (0, 0, 1, 0), (-0.512, 0.582, -1.562, 1))
    origin = fh4_glass.DoorDraw(
        0, "glass", 0, "InteriorWindows", "glasslrint", "car_window_interior", "boneDoorLR", transform
    )
    pane = fh4_glass.DoorSection("window", 1, 0, (), [0, 1, 2], origin)
    scene.cockpit = [SimpleNamespace(subsections=[pane])]
    assert hs.forza_info("MIN_Traveller_65", {}, "FH4", car=car, dims=dims).doors == 2
    # Same transform between the axles on a longer wheelbase.
    dims.wheelbase = 3.5
    assert hs.forza_info("ZZZ_Test_08", {}, "FH4", car=car, dims=dims).doors == 4


def test_welded_side_handles_reassembles_crease_split_chrome_bar():
    """Sharp-edged chrome bar handles split along 90-degree creases into < 12-triangle faces
    (FOR_CountrySquire_66) weld by position within one material, while trim above the beltline
    (cab-roof moulding on FOR_SVTRaptor_12) is rejected."""
    import numpy as np

    # Build a 16-triangle rectangular chrome bar at z=[1.00, 1.19], y=[0.66, 0.71], x=[0.95, 1.00],
    # with 8 disconnected 2-triangle faces sharing 3D positions but distinct vertex indices.
    pos_list = []
    tri_list = []
    zs = np.linspace(1.00, 1.19, 5)
    for k in range(4):
        z0, z1 = float(zs[k]), float(zs[k + 1])
        # Front face (2 tris, fresh vertex indices)
        base = len(pos_list)
        pos_list.extend([(0.98, 0.66, z0), (0.98, 0.66, z1), (0.98, 0.71, z1), (0.98, 0.71, z0)])
        tri_list.extend([(base, base + 1, base + 2), (base, base + 2, base + 3)])
        # Top face (2 tris, fresh vertex indices sharing the top edge in 3D)
        base = len(pos_list)
        pos_list.extend([(0.95, 0.71, z0), (0.95, 0.71, z1), (0.98, 0.71, z1), (0.98, 0.71, z0)])
        tri_list.extend([(base, base + 1, base + 2), (base, base + 2, base + 3)])

    all_pos = np.asarray(pos_list, dtype=np.float64)
    all_tri_v = np.asarray(tri_list, dtype=np.int32)
    n_tris = len(all_tri_v)
    all_non_handle = np.zeros(n_tris, dtype=bool)
    all_mat = np.zeros(n_tris, dtype=np.int32)
    # Each 2-tri face is its own index-connected component (count = 2 < 12).
    tri_comp = np.repeat(np.arange(n_tris // 2, dtype=np.int32), 2)
    comp_counts = np.full(n_tris // 2, 2, dtype=np.int32)

    # Below window sill glass_y=(0.752, 1.117): detected as a single horizontal handle.
    found = hs._welded_side_handles(
        all_pos, all_tri_v, all_non_handle, all_mat, tri_comp, comp_counts, 0.0, 1.0, (0.752, 1.117)
    )
    assert len(found) == 1
    assert abs(found[0][0] - 1.095) < 1e-3 and abs(found[0][1] - 0.685) < 1e-3

    # Same geometry sitting above the window sill (cab-roof trim): rejected by beltline cap.
    above_sill = hs._welded_side_handles(
        all_pos, all_tri_v, all_non_handle, all_mat, tri_comp, comp_counts, 0.0, 1.0, (0.50, 0.65)
    )
    assert above_sill == []

    # Paint/glass triangles (all_non_handle=True) are ignored.
    painted = hs._welded_side_handles(
        all_pos, all_tri_v, np.ones(n_tris, dtype=bool), all_mat, tri_comp, comp_counts, 0.0, 1.0, (0.752, 1.117)
    )
    assert painted == []

    # Mirrored left/right parity: flipping X and sign=-1.0 produces the exact same handle,
    # and a strip crossing 0.5 m (0.45..0.55 m) is rejected symmetrically for both signs.
    mirrored_pos = all_pos.copy()
    mirrored_pos[:, 0] *= -1.0
    found_neg = hs._welded_side_handles(
        mirrored_pos, all_tri_v, all_non_handle, all_mat, tri_comp, comp_counts, 0.0, -1.0, (0.752, 1.117)
    )
    assert found_neg == found

    straddle_pos = all_pos.copy()
    straddle_pos[:, 0] = np.where(straddle_pos[:, 0] > 0.96, 0.55, 0.45)
    straddle_neg = straddle_pos.copy()
    straddle_neg[:, 0] *= -1.0
    assert (
        hs._welded_side_handles(
            straddle_pos, all_tri_v, all_non_handle, all_mat, tri_comp, comp_counts, 0.0, 1.0, (0.752, 1.117)
        )
        == []
    )
    assert (
        hs._welded_side_handles(
            straddle_neg, all_tri_v, all_non_handle, all_mat, tri_comp, comp_counts, 0.0, -1.0, (0.752, 1.117)
        )
        == []
    )

    # Exact-position welding: two disconnected 8-triangle halves separated by 0.2 mm stay separate
    # (each < 12 tris, so neither merges into a handle).
    gap_pos = all_pos.copy()
    gap_pos[len(gap_pos) // 2 :, 2] += 0.0002
    assert (
        hs._welded_side_handles(
            gap_pos, all_tri_v, all_non_handle, all_mat, tri_comp, comp_counts, 0.0, 1.0, (0.752, 1.117)
        )
        == []
    )


def _gamedb(path: Path, media: str) -> Path:
    """A gamedb.slt with one car: a 2008 V8 RWD saloon (FamilyBodyID 7) of an unknown make."""
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE Data_Car (Id, MediaName, Year, FamilyBodyID, CurbWeight, DriveTypeID, EngineConfigID,"
        " CylinderID, SimPeakPower, AspirationTypeId);"
        "CREATE TABLE List_Cylinders (CylinderID, Number, Rotors);"
        "CREATE TABLE Data_CarBody (Id);"
        "INSERT INTO List_Cylinders VALUES (8, 8, 0);"
    )
    con.execute("INSERT INTO Data_Car VALUES (1, ?, 2008, 7, 17, 2, 1, 8, 2000, 1)", (media,))
    con.commit()
    con.close()
    return path


def _survey_host(spool, doors):
    return {
        "id": spool,
        "model": f"Test_Saloon_{doors}door_2008",
        "body": "sedan",
        "doors": doors,
        "category": 0x10,
        "category_name": "civilian",
        "problems": [],
        "gauges": [1, 2],
        "wheelbase": 2.8,
        "mass": 1700.0,
        "stats": {"Picture1": "zzz_saloon", "Year": 2008, "Cylinders": "V8", "PowerMetric": 200, "Drivetrain": "RWD"},
    }


def test_plan_picks_the_host_the_build_picks():
    """port_batch's plan and port_car.pick_hosts (the build) pick one host for a car
    whose carbin says 2 doors while its body class says 4 (issue #239)."""
    from dsfforza.build import port_batch, port_car

    media = "ZZZ_Saloon_08"
    hosts = [_survey_host(10, 4), _survey_host(20, 2)]  # alike but for the door count
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        db = _gamedb(tmp / "gamedb.slt", media)
        cache = tmp / "cache"
        source = forza_roster.Source("FH1", "FH1", "media/cars/zzz.zip", 0, 0, "car")
        cars = {media.lower(): forza_roster.Car(media, [source], 2008)}
        args = SimpleNamespace(host="auto", sound_host=None, dsf=None, allow_special_hosts=False, cache=cache)

        def carbin_doors(folder, name, *_a, **_k):
            return 2 if (Path(folder) / f"{name}.carbin").exists() else None

        with (
            mock.patch.object(hs, "survey", lambda *_a, **_k: hosts),
            mock.patch.object(hs, "_carbin_doors", carbin_doors),
            mock.patch.object(hs, "DOORS_MEMO", tmp / "carbin-doors.json"),
        ):
            [before] = port_batch.describe_cars(cars, [(media, None)], None, {"FH1": db}, cache)
            assert (before.host, before.host_guess) == (10, True)  # not extracted: 4 doors from the class

            folder = port_car.car_folder(cache, "FH1", media)  # as extract_car leaves it
            folder.mkdir(parents=True)
            (folder / f"{media}.carbin").write_bytes(b"")
            [plan] = port_batch.describe_cars(cars, [(media, None)], None, {"FH1": db}, cache)
            host, _, _ = port_car.pick_hosts(args, media, "FH1", folder, db, [], lambda _text: None)
            assert (plan.host, plan.host_guess) == (host, False) == (20, False)


def test_ruf_rt12_ranks_above_ctr3_when_usable():
    """Once vanilla 243 (RUF RT12) is usable (issue #334), both Forza RT12 models pick it
    over 240 (RUF CTR3) by model family and wheelbase."""
    ctr3 = {
        "id": 240,
        "model": "RUF_CTR3_2010",
        "body": "supercar",
        "doors": 2,
        "category": 0x12,
        "category_name": "super car",
        "problems": [],
        "gauges": [1, 2],
        "wheelbase": 2.626,
        "track": 1.54,
        "length": 4.45,
        "height": 1.20,
        "mass": 1400.0,
        "stats": {
            "Picture1": "ruf_ctr3",
            "Year": "2010",
            "Cylinders": "H6 BiTurbo",
            "PowerMetric": "515",
            "Drivetrain": "RWD",
        },
    }
    rt12 = {
        "id": 243,
        "model": "RUF_RT12_2010",
        "body": "coupe",
        "doors": 2,
        "category": 0x12,
        "category_name": "super car",
        "problems": [],
        "gauges": [1, 2],
        "wheelbase": 2.345,
        "track": 1.50,
        "length": 4.46,
        "height": 1.26,
        "mass": 1500.0,
        "stats": {
            "Picture1": "ruf_rt12",
            "Year": "2010",
            "Cylinders": "H6 BiTurbo",
            "PowerMetric": "478",
            "Drivetrain": "RWD",
        },
    }
    for media, model, drive, power_kw, mass in (
        ("RUF_Rt12S_11", "rt12s", "RWD", 504.0, 1540.0),
        ("RUF_Rt12R_11", "rt12r", "AWD", 537.0, 1476.0),
    ):
        car = hs.ForzaInfo(
            media,
            "FM4",
            2011,
            "ruf",
            model,
            hs.Engine(6, "F", "turbo", power_kw),
            drive,
            "supercar",
            2,
            mass,
            2.351,
            1.6,
            4.55,
            1.49,
        )
        ranking = hs.rank(car, [ctr3, rt12])
        assert ranking[0].id == 243 and ranking[0].excluded is None
        assert ranking[0].score > ranking[1].score + 15.0
