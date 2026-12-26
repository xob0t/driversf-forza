"""Tests for host-free vehicleStats metadata derivation and register.lua overrides.

uv run python -m tests vehiclestats_meta
"""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

from lupa import lua51

from dsfforza import REPO
from dsfforza.build import vehiclestats_meta as vm

LUA_DIR = REPO / "tools" / "game" / "lua"
BS = chr(92)
LOADER = (
    "return function(src, name) local fn, err = loadstring(src, name) "
    "if not fn then return false, err end return pcall(fn) end"
)


def _rec(**overrides) -> vm.ForzaCarRecord:
    base = {
        "media": "NIS_370Z_10",
        "year": 2010,
        "power_kw": 248.0,
        "torque_nm": 366.0,
        "mass_kg": 1482.0,
        "drivetrain": "RWD",
        "base_cost": 34000.0,
        "car_engine_config": "V",
        "engine_config": "V",
        "cylinders": 6,
        "rotors": False,
        "aspiration": "Natural",
        "diesel": False,
        "family_body_id": 10,
        "car_type_id": 1,
        "engine_placement_id": 1,
        "region_id": 1,
        "top_speed_mph": 155.0,
    }
    base.update(overrides)
    return vm.ForzaCarRecord(**base)


def test_format_cylinders_covers_all_engine_layouts_and_length_cap():
    cases = [
        (_rec(engine_config="V", cylinders=8, aspiration="Natural"), "V8"),
        (_rec(engine_config="I", cylinders=4, aspiration="Turbo"), "L4 Turbo"),
        (_rec(engine_config="I", cylinders=5, aspiration="Turbo"), "L5 Turbo"),
        (_rec(engine_config="F", cylinders=6, aspiration="Twin Turbo"), "H6 BiTurbo"),
        (_rec(engine_config="V", cylinders=8, aspiration="DSC"), "V8 S/Chgr"),
        (_rec(engine_config="V", cylinders=8, aspiration="CSC"), "V8 S/Chgr"),
        (_rec(engine_config="W", cylinders=12, aspiration="Twin Turbo"), "W12 BiTurbo"),
        (_rec(engine_config="V", cylinders=12, aspiration="Twin Turbo", diesel=True), "V12 TD"),
        (_rec(engine_config="I", cylinders=6, aspiration="Natural", diesel=True), "L6 Diesel"),
        (_rec(car_engine_config="E", engine_config=None, cylinders=0, aspiration="None"), "Electric"),
        (_rec(car_engine_config="SPH", engine_config="I", cylinders=4, aspiration="Natural"), "L4 Hybrid"),
        (_rec(car_engine_config="SPH", engine_config=None, cylinders=4, aspiration="Natural"), "4-Cyl Hybrid"),
        (_rec(car_engine_config="PH", engine_config=None, cylinders=0, aspiration="Natural"), "Hybrid"),
        (_rec(engine_config="Rotary", cylinders=2, rotors=True, aspiration="Twin Turbo"), "2-Rotor BiTurbo"),
        (_rec(engine_config="Rotary", cylinders=4, rotors=True, aspiration="Natural"), "4-Rotor"),
        (_rec(engine_config="I", cylinders=4, aspiration="Both Turbo/SC"), "L4 Turbo/SC"),
        (_rec(engine_config="W", cylinders=16, aspiration="Quad Turbo"), "W16 QuadTurbo"),
    ]
    for rec, expected in cases:
        got = vm.format_cylinders(rec)
        assert got == expected, (rec, got, expected)
        assert len(got) <= vm.MAX_CYLINDERS_LEN


def test_snap_price_bounds_and_grid():
    assert vm.snap_price(1.0) == 500
    assert vm.snap_price(500.0) == 500
    assert vm.snap_price(14800.0) == 15000
    assert vm.snap_price(5_000_000.0) == 1_000_000
    for step in vm.PRICE_GRID:
        assert vm.snap_price(float(step)) == step


def test_price_and_tier_progression_and_fallback():
    econ_p = vm.predict_price(8000, 75, 1100, 2005, "FWD")
    econ_t = vm.predict_tier(8000, 75, 1100, 2005, "FWD")
    sport_p = vm.predict_price(34000, 248, 1482, 2010, "RWD")
    sport_t = vm.predict_tier(34000, 248, 1482, 2010, "RWD")
    super_p = vm.predict_price(450000, 493, 1746, 2010, "AWD")
    super_t = vm.predict_tier(450000, 493, 1746, 2010, "AWD")
    assert econ_p < sport_p < super_p
    assert econ_t <= sport_t <= super_t
    assert 1 <= econ_t <= 2 and 2 <= sport_t <= 4 and super_t == 5
    assert econ_p in vm.PRICE_GRID and sport_p in vm.PRICE_GRID and super_p in vm.PRICE_GRID

    # Zero BaseCost (traffic car) uses specs-only fallback cleanly
    fb_p = vm.predict_price(0.0, 120.0, 1480.0, 2007, "FWD")
    fb_t = vm.predict_tier(0.0, 120.0, 1480.0, 2007, "FWD")
    assert fb_p in vm.PRICE_GRID and 500 <= fb_p <= 10000
    assert 1 <= fb_t <= 3

    # Extreme synthetic inputs clamp log_price before math.exp (never OverflowError)
    assert vm.predict_price(1e30, 1e12, 500.0, 2020, "RWD") == 1_000_000
    assert vm.predict_price(0.0, 1e12, 500.0, 2020, "AWD") == 1_000_000
    assert vm.predict_price(1.0, 1.0, 50000.0, 1950, "FWD") == 500


def test_classify_online_group_all_categories():
    assert (
        vm.classify_online_group(_rec(region_id=3, engine_placement_id=1, cylinders=8, family_body_id=10, year=1969))
        == vm.ONLINE_GROUPS["MUSCLE"]
    )
    assert vm.classify_online_group(_rec(family_body_id=7, year=2010)) == vm.ONLINE_GROUPS["SALOON"]
    assert vm.classify_online_group(_rec(family_body_id=10, region_id=2, year=1965)) == vm.ONLINE_GROUPS["CLASSIC"]
    assert vm.classify_online_group(_rec(car_type_id=3, family_body_id=17, year=2010)) == vm.ONLINE_GROUPS["SPECIALITY"]
    assert vm.classify_online_group(_rec(family_body_id=6, mass_kg=2400, year=2008)) == vm.ONLINE_GROUPS["LARGE"]
    assert vm.classify_online_group(_rec(family_body_id=10, region_id=1, year=2010)) == vm.ONLINE_GROUPS["SPORT"]
    assert vm.classify_online_group(_rec(family_body_id=11, year=2011)) == vm.ONLINE_GROUPS["EXOTIC"]

    # FamilyBodyID=1 uncategorized traffic: light compacts/sedans -> SALOON, classic -> CLASSIC,
    # heavy commercial trucks/buses (even with CarTypeID=3 like BUS_TOUR_12) -> LARGE.
    assert vm.classify_online_group(_rec(family_body_id=1, mass_kg=1223, year=2005)) == vm.ONLINE_GROUPS["SALOON"]
    assert vm.classify_online_group(_rec(family_body_id=1, mass_kg=1595, year=2004)) == vm.ONLINE_GROUPS["SALOON"]
    assert vm.classify_online_group(_rec(family_body_id=1, mass_kg=798, year=1963)) == vm.ONLINE_GROUPS["CLASSIC"]
    assert (
        vm.classify_online_group(_rec(family_body_id=1, car_type_id=3, mass_kg=5000, year=2012))
        == vm.ONLINE_GROUPS["LARGE"]
    )
    # Full-size vans in FamilyBodyID=5 (GMC_Vandura_83) and FamilyBodyID=6 (FOR_TransitSSV_11) -> LARGE.
    assert vm.classify_online_group(_rec(family_body_id=5, mass_kg=2532, year=1983)) == vm.ONLINE_GROUPS["LARGE"]
    assert vm.classify_online_group(_rec(family_body_id=6, mass_kg=2038, year=2011)) == vm.ONLINE_GROUPS["LARGE"]


def test_derive_from_record_units_and_exports():
    meta = vm.derive_from_record(_rec())
    assert meta.year == "2010"
    assert meta.cylinders == "V6"
    assert meta.drivetrain == "RWD"
    assert meta.power_metric == "248"
    assert meta.power_imperial == str(round(248.0 * vm.KW_TO_BHP))
    assert meta.torque_metric == "366"
    assert meta.torque_imperial == str(round(366.0 * vm.NM_TO_LBFT))
    assert meta.weight_metric == "1482"
    assert meta.weight_imperial == str(round(1482.0 * vm.KG_TO_LB))
    assert meta.online_group == vm.ONLINE_GROUPS["SPORT"]
    assert meta.tier == 3
    assert meta.price in vm.PRICE_GRID and 5000 <= meta.price <= 30000
    assert meta.speed is not None and 0.05 <= meta.speed <= 1.0
    assert meta.strength is not None and 0.05 <= meta.strength <= 1.0
    assert meta.drift is not None and 0.05 <= meta.drift <= 1.0

    lua_fields = meta.to_lua_fields()
    assert lua_fields["powerMetric"] == "248"
    assert lua_fields["tier"] == meta.tier
    assert lua_fields["price"] == meta.price
    vs_fields = meta.to_vehiclestats()
    assert vs_fields["PowerMetric"] == "248"
    assert vs_fields["Tier"] == meta.tier
    assert vs_fields["Price"] == meta.price


def test_load_forza_record_synthetic_sqlite():
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "test.slt"
        con = sqlite3.connect(db_path)
        con.executescript(
            """
            CREATE TABLE Data_Car (
                Id INTEGER, MediaName TEXT, Year INTEGER, ClassID INTEGER, CarTypeID INTEGER,
                FamilyBodyID INTEGER, EnginePlacementID INTEGER, RegionID INTEGER,
                CurbWeight REAL, BaseCost REAL, SimPeakPower REAL, SimPeakTorque REAL,
                "TopSpeed-mph" REAL, DriveTypeID INTEGER, EngineConfigID INTEGER,
                CylinderID INTEGER, AspirationTypeId INTEGER
            );
            CREATE TABLE List_DriveType (ID INTEGER, DriveType TEXT);
            CREATE TABLE List_EngineConfig (ConfigID INTEGER, EngineConfig TEXT);
            CREATE TABLE List_Cylinders (CylinderID INTEGER, Number INTEGER, Rotors INTEGER);
            CREATE TABLE List_Aspiration (AspirationID INTEGER, Aspiration TEXT);
            CREATE TABLE List_UpgradeEngine (Ordinal INTEGER, EngineID INTEGER, IsStock INTEGER);
            CREATE TABLE Data_Engine (EngineID INTEGER, ConfigID INTEGER, CylinderID INTEGER, AspirationID_Stock INTEGER, Diesel INTEGER, Rotary INTEGER);
            CREATE TABLE List_UpgradeCarBody (Ordinal INTEGER, CarBodyID INTEGER, IsStock INTEGER);
            CREATE TABLE List_UpgradeCarBodyWeight (CarBodyID INTEGER, Mass REAL, IsStock INTEGER);

            INSERT INTO List_DriveType VALUES (1, 'FWD'), (2, 'RWD'), (3, 'AWD');
            INSERT INTO List_EngineConfig VALUES (1, 'V'), (3, 'I'), (6, 'E');
            INSERT INTO List_Cylinders VALUES (1, 4, 0), (4, 8, 0), (10, 0, 0);
            INSERT INTO List_Aspiration VALUES (1, 'Natural'), (2, 'Turbo'), (8, 'None');

            INSERT INTO Data_Car VALUES (1, 'TST_Muscle_69', 1969, 4, 1, 10, 1, 3, 16.5, 45000, 2800, 5.6, 145, 2, 1, 4, 1);
            INSERT INTO List_UpgradeEngine VALUES (1, 10, 1);
            INSERT INTO Data_Engine VALUES (10, 1, 4, 1, 0, 0);
            INSERT INTO List_UpgradeCarBody VALUES (1, 100, 1);
            INSERT INTO List_UpgradeCarBodyWeight VALUES (100, 1600.0, 1);

            INSERT INTO Data_Car VALUES (2, 'TST_EV_12', 2012, 5, 1, 10, 2, 3, 12.5, 128000, 2150, 4.0, 125, 2, 6, 10, 8);
            """
        )
        con.commit()
        con.close()

        m1 = vm.derive("TST_Muscle_69", [db_path])
        assert m1.cylinders == "V8"
        assert m1.online_group == vm.ONLINE_GROUPS["MUSCLE"]
        assert m1.weight_metric == "1600"
        assert m1.power_metric == "280"

        m2 = vm.derive("TST_EV_12", [db_path])
        assert m2.cylinders == "Electric"
        assert m2.weight_metric == "1250"
        assert m2.drivetrain == "RWD"

        try:
            vm.load_forza_record("MISSING_CAR", [db_path])
            raise AssertionError("expected KeyError")
        except KeyError:
            pass


def test_load_forza_record_prefers_playable_over_non_selectable_stub():
    """FH1 AI-traffic stubs (IsSelectable=0) must not shadow playable rows in another DB."""
    schema = """
        CREATE TABLE Data_Car (
            Id INTEGER, MediaName TEXT, Year INTEGER, CurbWeight REAL, BaseCost REAL,
            SimPeakPower REAL, SimPeakTorque REAL, "TopSpeed-mph" REAL, DriveTypeID INTEGER,
            EngineConfigID INTEGER, CylinderID INTEGER, AspirationTypeId INTEGER,
            IsDrivable INTEGER, IsSelectable INTEGER
        );
        CREATE TABLE List_DriveType (ID INTEGER, DriveType TEXT);
        CREATE TABLE List_EngineConfig (ConfigID INTEGER, EngineConfig TEXT);
        CREATE TABLE List_Cylinders (CylinderID INTEGER, Number INTEGER, Rotors INTEGER);
        CREATE TABLE List_Aspiration (AspirationID INTEGER, Aspiration TEXT);
        INSERT INTO List_DriveType VALUES (1, 'FWD'), (2, 'RWD'), (3, 'AWD');
        INSERT INTO List_EngineConfig VALUES (3, 'I'), (6, 'E');
        INSERT INTO List_Cylinders VALUES (10, 0, 0), (11, 3, 0);
        INSERT INTO List_Aspiration VALUES (1, 'Natural'), (8, 'None');
    """
    with tempfile.TemporaryDirectory() as tmp:
        fh1 = Path(tmp) / "fh1.slt"
        fm4 = Path(tmp) / "fm4.slt"
        for path, sql in (
            (
                fh1,
                """
                INSERT INTO Data_Car VALUES (1, 'NIS_Leaf_11', 2011, 15.24, 30000, 800, 2.8, 90, 1, 3, 11, 1, 1, 0);
                INSERT INTO Data_Car VALUES (2, 'FH1_Traffic_05', 2005, 14.0, 0, 1000, 1.8, 110, 1, 3, 11, 1, 1, 0);
                """,
            ),
            (
                fm4,
                """
                INSERT INTO Data_Car VALUES (1, 'NIS_Leaf_11', 2011, 15.24, 30000, 800, 2.8, 90, 1, 6, 10, 8, 1, 1);
                """,
            ),
        ):
            con = sqlite3.connect(path)
            con.executescript(schema + sql)
            con.commit()
            con.close()

        # Playable FM4 row beats FH1 IsSelectable=0 stub even when FH1 is listed first.
        leaf = vm.derive("NIS_Leaf_11", [fh1, fm4])
        assert leaf.cylinders == "Electric"
        # Traffic-only car with no playable row anywhere still resolves via fallback.
        traffic = vm.derive("FH1_Traffic_05", [fh1, fm4])
        assert traffic.cylinders == "L3"


def _run_register_lua(ported_lua: str, hud_lua: str | None = None):
    """Run tools/game/lua/dsfcars/register.lua in lupa with a self-contained stub table."""
    lua = lua51.LuaRuntime(unpack_returned_tuples=True)
    g = lua.globals()
    logs: list[str] = []
    g.print = lambda *a: logs.append(" ".join(str(x) for x in a))
    loader = lua.execute(LOADER)
    over = {
        f"dsfcars{BS}ported.lua": ported_lua,
        f"dsfcars{BS}hud.lua": hud_lua,
        f"dsfcars{BS}config.lua": None,
        f"dsfcars{BS}packages.lua": None,
        f"dsfcars{BS}packages_hud.lua": None,
        f"dsfcars{BS}traffic.lua": None,
    }

    def user_open(name):
        name = str(name)
        if name in over:
            return (False, "missing") if over[name] is None else loader(over[name], name)
        path = LUA_DIR / name.replace(BS, "/")
        return loader(path.read_text(encoding="utf-8"), name) if path.exists() else (False, "missing")

    g.user_open = user_open
    lua.execute(
        """
        vehicleStats = {
          [227] = {
            Manufacturer = 53, Model = 175, Year = "2009", Cylinders = "V6",
            PowerImperial = "332", PowerMetric = "248",
            TorqueImperial = "270", TorqueMetric = "366",
            WeightImperial = "3232", WeightMetric = "1466",
            Drivetrain = "RWD", ManufacturerName = "ID:242767", ModelName = "ID:242862",
            OnlineGroup = "231207", Picture1 = "nissan_370z",
            Picture2 = "nissan_370z_icon_large", Picture3 = "nissan_370z_icon_small",
            Price = 15000, Tier = 3, UnlockedInGarage = 4,
            Selectable = true, UPlay = false, UniqueKey = false,
            Speed = 0.6, Strength = 0.34, Drift = 0.66
          },
          [266] = {
            Manufacturer = 62, Model = 84, Year = "2007", Cylinders = "V6 Turbo",
            PowerImperial = "232", PowerMetric = "173",
            TorqueImperial = "274", TorqueMetric = "371",
            WeightImperial = "3876", WeightMetric = "1758",
            Drivetrain = "RWD", ManufacturerName = "ID:242747", ModelName = "ID:242908",
            OnlineGroup = "231203", Picture1 = "unlicensed_asym_desanne_civ",
            Picture2 = "unlicensed_asym_desanne_civ_icon_large", Picture3 = "unlicensed_asym_desanne_civ_icon_small",
            Price = 0, Tier = 1,
            Selectable = false, UPlay = false, UniqueKey = false,
            Speed = 0.62, Strength = 0.41, Drift = 0.6
          }
        }
        ProfileSettings = {
          SetVehicleUnlocked = function() end,
          SetVehicleOwned = function() end,
          GetVehicleUnlocked = function(id)
            local k = id - 8000000
            if k == 0 or k == 1 then return true end
            if k >= 0x1000 and k < 0x2000 then return (k - 0x1000) <= 120 end
            if k >= 0x2000 and k < 0x3000 then return (k - 0x2000) <= 999 end
            if k >= 0x3000 and k < 0x4000 then return (k - 0x3000) <= 1000 end
            return false
          end,
          GetVehicleOwned = function() return false end,
        }
        InterestingVehicleManager = { SetInterestingVehicleRegions = function() end,
          IsEnabled = function() return true end, GetDesiredSlotCount = function() return 3 end }
        spooling = { interestingVehicles = {}, missionSpecificVehiclePots = { ["All chapters"] = {62} } }
        addUserUpdateFunction = function() end
        removeUserUpdateFunction = function() end
        TrafficSpooler = { Busy = function() return false end }
        """
    )
    ok, mod = user_open(f"dsfcars{BS}register.lua")
    assert ok, f"register.lua failed: {mod}"
    return lua, mod, logs


def test_register_lua_overrides_all_host_free_metadata_fields():
    ported = """
    return { cars = {
      [304] = {
        host = 266, media = "LAM_LP6704SV_10", make = "Lamborghini", model = "Murcielago LP 670-4 SV",
        year = "2010", cylinders = "V12", drivetrain = "AWD",
        powerImperial = "661", powerMetric = "493",
        torqueImperial = "488", torqueMetric = "661",
        weightImperial = "3849", weightMetric = "1746",
        onlineGroup = "231208", tier = 5, price = 500000,
        speed = 0.99, strength = 0.41, drift = 0.66,
      },
      [305] = {
        -- Completely host-free entry (no host key at all)
        media = "TES_RoadsterS_11", make = "Tesla", model = "Roadster Sport",
        year = "2011", cylinders = "Electric", drivetrain = "RWD",
        powerImperial = "288", powerMetric = "215",
        torqueImperial = "295", torqueMetric = "400",
        weightImperial = "2723", weightMetric = "1235",
        onlineGroup = "231207", tier = 4, price = 50000,
        speed = 0.72, strength = 0.28, drift = 0.60,
      },
      [306] = {
        -- Legacy entry omitting all new metadata fields (100% backward compatible)
        host = 266, media = "OLD_Car_05", make = "OldMake", model = "OldModel",
        year = "2005", speed = 0.5, strength = 0.4, drift = 0.3,
      },
      [307] = {
        -- Exact vanilla match (227 nissan_370z) WITH host-free metadata keeps Forza year & overrides specs
        host = 266, media = "NIS_370Z_10", make = "Nissan", model = "370Z",
        year = "2010", cylinders = "V6", drivetrain = "RWD",
        powerImperial = "333", powerMetric = "248",
        torqueImperial = "270", torqueMetric = "366",
        weightImperial = "3267", weightMetric = "1482",
        onlineGroup = "231207", tier = 3, price = 15000,
      },
      [308] = {
        -- Imperial-only metadata still triggers hasHostFreeMeta; non-numeric tier/price ignored safely
        host = 266, media = "NIS_370Z_10", make = "Nissan", model = "370Z",
        year = "2010", powerImperial = "333", tier = "bad", price = false,
      },
    } }
    """
    hud = """
    return {
      [304] = { Manufacturer = 49, Model = 160, Picture1 = "dsfforza_lam_lp6704sv_10", GarageEmblem = 1 },
      [305] = { Manufacturer = 145, Model = 161, Picture1 = "dsfforza_tes_roadsters_11", GarageEmblem = 1 },
    }
    """
    lua, mod, _ = _run_register_lua(ported, hud)
    stats = lua.globals().vehicleStats

    # 304: overrides every single Desanne 266 field
    s304 = stats[304]
    assert s304.Year == "2010"
    assert s304.Cylinders == "V12"
    assert s304.Drivetrain == "AWD"
    assert s304.PowerImperial == "661" and s304.PowerMetric == "493"
    assert s304.TorqueImperial == "488" and s304.TorqueMetric == "661"
    assert s304.WeightImperial == "3849" and s304.WeightMetric == "1746"
    assert s304.OnlineGroup == "231208"
    assert s304.Tier == 5 and s304.Price == 500000
    assert s304.Picture1 == "dsfforza_lam_lp6704sv_10"
    assert s304.Selectable is True and s304.UPlay is False and s304.UniqueKey is False

    # 305: host=nil builds cleanly with no donor row and probeOnce() does not error
    s305 = stats[305]
    assert s305.Cylinders == "Electric" and s305.Tier == 4 and s305.Price == 50000
    assert s305.Picture1 == "dsfforza_tes_roadsters_11" and s305.Selectable is True
    mod.probeOnce()

    # 306: legacy entry still inherits Desanne 266 defaults cleanly
    s306 = stats[306]
    assert s306.Year == "2005"
    assert s306.Cylinders == "V6 Turbo"
    assert s306.Tier == 1 and s306.Price == 0
    assert s306.OnlineGroup == "231203"

    # 307: exact vanilla match keeps Forza year when host-free metadata is supplied
    s307 = stats[307]
    assert s307.Year == "2010"
    assert s307.WeightMetric == "1482"
    assert s307.Tier == 3 and s307.Price == 15000

    # 308: imperial-only override keeps Forza year; non-numeric tier/price do not overwrite source ints
    s308 = stats[308]
    assert s308.Year == "2010" and s308.PowerImperial == "333"
    assert s308.Tier == 3 and s308.Price == 15000


def test_real_gamedb_loo_fits_and_regressions_if_present():
    """Verify held-out 48-pair LOO, shipped fit parity, and real-DB edge cases when local DBs exist."""
    lua_path = REPO / "out" / "lua-src" / "LuaScripts" / "vehiclestats" / "vehiclestats.lua"
    fh1_db = REPO / "out" / "db" / "fh1_gamedb.slt"
    fm4_db = REPO / "out" / "db" / "fm4_gamedb.slt"
    if not (lua_path.exists() and fh1_db.exists() and fm4_db.exists()):
        return

    # All 4 shipped fit tuples match live _fit_linear through _specs_vector.
    refit = vm.fit_coefficients(lua_path=lua_path)
    for shipped, live, label in (
        (vm.PRICE_OLS_FIT, refit["price_ols"], "PRICE_OLS_FIT"),
        (vm.TIER_OLS_FIT, refit["tier_ols"], "TIER_OLS_FIT"),
        (vm.PRICE_SPECS_FALLBACK_FIT, refit["price_fallback"], "PRICE_SPECS_FALLBACK_FIT"),
        (vm.TIER_SPECS_FALLBACK_FIT, refit["tier_fallback"], "TIER_SPECS_FALLBACK_FIT"),
    ):
        assert len(shipped) == len(live), label
        for a, b in zip(shipped, live, strict=True):
            assert abs(a - b) < 1e-5, (label, shipped, live)

    # Playable-first DB lookup regressions: FH1 IsSelectable=0 stubs must not shadow FM4 playable rows.
    assert vm.derive("NIS_Leaf_11").cylinders == "Electric"
    assert vm.derive("TOY_Prius_11").cylinders == "L4 Hybrid"
    # FamilyBodyID=1 commercial vs passenger traffic regressions.
    assert vm.derive("BUS_TOUR_12").online_group == vm.ONLINE_GROUPS["LARGE"]
    assert vm.derive("FOR_FocusZX4_05").online_group == vm.ONLINE_GROUPS["SALOON"]
    assert vm.derive("TOY_Camry_07").online_group == vm.ONLINE_GROUPS["SALOON"]
    assert vm.derive("VW_Beetle_66").online_group == vm.ONLINE_GROUPS["CLASSIC"]

    res = vm.run_loo(lua_path=lua_path)
    assert res["n"] == 48.0
    assert res["price_med_log10"] <= 0.20, res
    assert res["price_spearman"] >= 0.84, res
    assert res["tier_mae"] <= 0.42, res
    assert res["tier_exact"] >= 0.65, res
    assert res["tier_within1"] >= 0.90, res
    assert res["cylinders_exact"] >= 0.85, res
    assert res["drivetrain_exact"] >= 0.90, res
    assert res["online_group_exact"] >= 0.75, res
