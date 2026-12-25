"""register.lua with and without dsfcars.asi's garage module, against stubbed
game APIs (lupa, Lua 5.1). Needs out/lua-src (src/dsfforza/game/game_data.py prepare, which
tools/worktree-setup.ps1 and port_batch run).

    uv run python tests/test_register_asi.py     # or every test: uv run python -m tests

Fakes 600 added cars (IDs 304..903, 70 makes) and checks: the magic-ID
detection, how many cars become Selectable, the group caps, and which
ProfileSettings setter calls guardProfile lets through. A plugin with the car
list window answers the cars-per-group query (k = 0x3000 + n), so a make keeps
all its cars in one group; one without it (cars=None) keeps groups at 20.

The cars of packages.lua are registered only when the plugin says its car
packages are loaded (k = 2, and k = 0x4000 + id per car; #511).
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from lupa import lua51

REPO = Path(__file__).resolve().parents[1]
LUA_DIR = REPO / "tools" / "game" / "lua"
STATS = REPO / "out" / "lua-src" / "LuaScripts" / "vehiclestats" / "vehiclestats.lua"
BS = chr(92)
MAGIC = 8000000
LOADER = (
    "return function(src, name) local fn, err = loadstring(src, name) "
    "if not fn then return false, err end return pcall(fn) end"
)


def ported(n: int = 600, makes: int = 70) -> str:
    rows = []
    for i in range(n):
        rows.append(
            f'[{304 + i}] = {{ host = 266, media = "T{i}", name = "Make{i % makes} M{i}", '
            f'make = "Make{i % makes}", model = "M{i}", year = "2010" }},'
        )
    return "return { cars = {\n" + "\n".join(rows) + "\n} }"


def run(
    asi: bool,
    groups: int = 120,
    max_id: int = 999,
    cars: str | None = None,
    hud: str | None = None,
    per_group: int | None = 1000,
    stats_extra: str = "",
    files: dict | None = None,
    packages: set[int] | None = None,
):
    """packages: the IDs whose car packages the plugin has loaded ([archive] packages on);
    None: the plugin's packages are off (or, with asi=False, there is no plugin)."""
    lua = lua51.LuaRuntime(unpack_returned_tuples=True)
    g = lua.globals()
    out: list[str] = []
    g.print = lambda *a: out.append(" ".join(str(x) for x in a))
    loader = lua.execute(LOADER)
    over = {f"dsfcars{BS}ported.lua": cars or ported(), f"dsfcars{BS}hud.lua": hud, f"dsfcars{BS}config.lua": None}
    over.update(files or {})  # other user files ({name: text, or None for missing})

    def user_open(name):
        name = str(name)
        if name == "raise.lua":  # a user script that raises
            raise RuntimeError("script error in raise.lua")
        if name in over:
            return (False, "missing") if over[name] is None else loader(over[name], name)
        path = LUA_DIR / name.replace(BS, "/")
        return loader(path.read_text(encoding="utf-8"), name) if path.exists() else (False, "missing")

    def unlocked(i):
        i = int(i)
        k = i - MAGIC
        if not asi or not 0 <= k < 0x5000:
            return False
        if k in (0, 1):
            return True
        if k == 2:
            return packages is not None
        if 0x4000 <= k < 0x5000:
            return packages is not None and k - 0x4000 in packages
        if 0x1000 <= k < 0x2000:
            return k - 0x1000 <= groups
        if 0x2000 <= k < 0x3000:
            return k - 0x2000 <= max_id
        if 0x3000 <= k < 0x4000:
            return per_group is not None and k - 0x3000 <= per_group
        return False

    g.user_open = user_open
    g.py_unlocked = unlocked
    if not STATS.exists():
        raise FileNotFoundError(f"{STATS}: run uv run dsff game_data prepare")
    lua.execute(STATS.read_text(encoding="utf-8"))
    lua.execute(stats_extra)
    lua.execute("""
    calls = {}
    owned = {}
    ProfileSettings = {
      SetVehicleUnlocked = function(id) table.insert(calls, id) end,
      SetVehicleOwned = function(id) table.insert(owned, id) end,
      GetVehicleUnlocked = function(id) return py_unlocked(id) end,
      GetVehicleOwned = function(id) return false end }
    InterestingVehicleManager = { SetInterestingVehicleRegions = function(r) end,
      IsEnabled = function() return true end, GetDesiredSlotCount = function() return 3 end }
    spooling = { interestingVehicles = {}, missionSpecificVehiclePots = { ["All chapters"] = {62} } }
    addUserUpdateFunction = function() end
    removeUserUpdateFunction = function() end
    TrafficSpooler = { Busy = function() return false end }
    """)
    ok, mod = user_open(f"dsfcars{BS}register.lua")
    if not ok:
        raise SystemExit(f"register.lua failed: {mod}")
    return lua, out


def check(asi: bool, per_group: int | None = 1000) -> list[str]:
    lua, out = run(asi, per_group=per_group)
    stats = lua.globals().vehicleStats
    groups = Counter()
    selectable_added = 0
    for sid in range(1000):
        e = stats[sid]
        if e is not None and e.Selectable:
            groups[str(e.ManufacturerName).upper()[:15]] += 1
            selectable_added += sid >= 304
    lua.execute("ProfileSettings.SetVehicleUnlocked(500); ProfileSettings.SetVehicleUnlocked(200)")
    calls = list(lua.globals().calls.values())
    errors = []
    limit = 120 if asi else 40
    if len(groups) > limit:
        errors.append(f"{len(groups)} groups > {limit}")
    cap = per_group if asi and per_group else 20
    if max(groups.values()) > cap:
        errors.append(f"a group has {max(groups.values())} cars (cap {cap})")
    if "ADDED CARS" in groups and asi and per_group and per_group > 20:
        errors.append("a FORZA group although the plugin's groups have no 20-car cap")
    if asi and selectable_added < 500:
        errors.append(f"only {selectable_added} added cars selectable")
    if not asi and selectable_added:
        errors.append(f"{selectable_added} cars at 304+ selectable without the plugin")
    if (500 in calls) != asi:
        errors.append(f"SetVehicleUnlocked(500) passed={500 in calls} with asi={asi}")
    print(
        f"asi={asi} per_group={per_group}: {selectable_added} of 600 added cars selectable, {len(groups)} groups "
        f"(largest {max(groups.values())}), setter calls {calls}"
    )
    print("  " + "\n  ".join(line for line in out if "dsfcars.asi" in line))
    return errors


def test_register_asi():
    problems = check(False) + check(True) + check(True, per_group=None)
    assert not problems, problems


def big_group(per_group: int | None) -> Counter:
    """55 added cars of one make: one group with a plugin whose groups have no 20-car cap,
    else 20 in the make's group and the rest in the shared FORZA groups."""
    n = 55
    cars = "return { cars = {\n" + "\n".join(
        f'[{304 + i}] = {{ host = 266, media = "B{i}", name = "Big B{i}", make = "Big", model = "B{i}", year = "2010" }},'
        for i in range(n)
    )
    cars += "\n} }"
    hud = "return {\n" + "\n".join(f'[{304 + i}] = {{ ManufacturerName = "ID:900001" }},' for i in range(n)) + "\n}"
    lua, _ = run(True, cars=cars, hud=hud, per_group=per_group)
    stats = lua.globals().vehicleStats
    return Counter(str(stats[304 + i].ManufacturerName) for i in range(n) if stats[304 + i].Selectable)


def test_big_group():
    assert big_group(1000) == Counter({"ID:900001": 55})
    old = big_group(None)
    assert old == Counter({"ID:900001": 20, "ADDED CARS": 20, "ADDED CARS 2": 15}), old


# Felony Rework's vehicleStats dummies (its whole-file vehiclestats.lua, research/felony-rework.md):
# Selectable placeholders above 303 with no model behind them.
FELONY_DUMMIES = """
for _, id in ipairs({622, 623}) do
  vehicleStats[id] = { ManufacturerName = "", ModelName = "NOTHING", Picture1 = "default_ability",
    Price = 1, Tier = 1, UnlockByActivity = "ClassicSurvival", Selectable = true }
end
"""


def test_other_mods_placeholders_past_303_stay_out_of_the_plugins_garage():
    """The plugin's garage walks IDs up to 999; only our cars are models there, so another
    mod's Selectable entry above 303 is hidden (the vanilla garage never reaches it) and takes
    no maker group. Without the plugin it is left alone."""
    cars = ported(100)  # IDs 304..403: port_batch never gives out 622 and 623 (RESERVED_IDS)
    lua, out = run(True, cars=cars, stats_extra=FELONY_DUMMIES)
    stats = lua.globals().vehicleStats
    assert not stats[622].Selectable and not stats[623].Selectable
    assert stats[622].UnlockByActivity == "ClassicSurvival"  # its unlock reward is untouched
    assert sum(1 for line in out if "is not a model" in line) == 2
    assert stats[304].Selectable  # our cars past 303 still are
    lua, _ = run(False, cars=cars, stats_extra=FELONY_DUMMIES)
    assert lua.globals().vehicleStats[622].Selectable


def test_registers_gc_wrapper_restarts_the_collector_when_a_file_raises():
    """register.lua wraps user_open itself (without the player bootstrap): the collector is
    restarted when a file raises, and the caller still gets the error."""
    lua, _ = run(True, cars=ported(10))
    lua.execute("""
    gc_calls = {}
    local gc = collectgarbage
    collectgarbage = function(what, ...) table.insert(gc_calls, what) return gc(what, ...) end
    raised_ok, raised = pcall(user_open, "raise.lua")
    """)
    g = lua.globals()
    assert g.raised_ok is False and "script error in raise.lua" in str(g.raised), g.raised
    assert list(g.gc_calls.values()) == ["stop", "restart"], list(g.gc_calls.values())


# An install's packages.lua and packages_hud.lua (dsff car_manager): free vanilla IDs and one past 303.
PACKAGE_IDS = (1, 2, 3, 400)
PACKAGES_LUA = (
    "return { cars = {\n"
    + "\n".join(
        f'[{i}] = {{ host = 266, media = "P{i}", make = "Pmake{i}", model = "P{i}", year = "2010" }},'
        for i in PACKAGE_IDS
    )
    + "\n} }"
)
PACKAGES_HUD = "return {\n" + "\n".join(f'[{i}] = {{ Picture1 = "dsfforza_p{i}" }},' for i in PACKAGE_IDS) + "\n}"
REGIONS = """
regions = {}
for i = 1, 17 do regions[i] = { vehicleList = { 62 } } end
InterestingVehicleManager.SetInterestingVehicleRegions(regions)
added = {}
for _, region in ipairs(regions) do
  for _, id in ipairs(region.vehicleList) do if id ~= 62 then added[id] = true end end
end
"""


def run_packages(*, asi: bool, packages: set[int] | None, ported_lua: str | None = None):
    """register.lua over an install's packages.lua; returns (registered IDs, IDs in traffic,
    log lines, the Lua state)."""
    files = {
        f"dsfcars{BS}packages.lua": PACKAGES_LUA,
        f"dsfcars{BS}packages_hud.lua": PACKAGES_HUD,
        f"dsfcars{BS}ported.lua": ported_lua,
    }
    lua, out = run(asi, files=files, packages=packages)
    lua.execute(REGIONS)
    g = lua.globals()
    stats = g.vehicleStats
    registered = {i for i in (*PACKAGE_IDS, 5) if stats[i] is not None}
    traffic = set(g.added.keys())
    return registered, traffic, out, lua


def test_full_garage_with_extended_plugin():
    # 150 vanilla SSLP IDs and two reserved rewards leave 2048 package
    # slots in 1..2200. Use free low IDs from the offline vehicleStats.
    vanilla, _ = run(False, cars="return { cars = {} }")
    ids = set(range(304, 2201)) - {622, 623}
    free = [i for i in range(1, 304) if vanilla.globals().vehicleStats[i] is None]
    ids.update(free[: 2048 - len(ids)])
    assert len(ids) == 2048
    files = {
        f"dsfcars{BS}ported.lua": None,
        f"dsfcars{BS}config.lua": "return { register = { writeProfile = true, interesting = false } }",
        f"dsfcars{BS}packages.lua": "return { cars = {"
        + "".join(f'[{i}]={{host=266,media="P{i}",make="Make",model="P{i}",year="2010"}},' for i in ids)
        + "} }",
        f"dsfcars{BS}packages_hud.lua": "return {"
        + "".join(f'[{i}]={{Picture1="image_{i}",ManufacturerName="ID:900001"}},' for i in ids)
        + "}",
    }
    lua, _ = run(True, files=files, packages=ids, max_id=2200, per_group=2201)
    g = lua.globals()
    assert all(g.vehicleStats[i].Selectable and g.vehicleStats[i].Picture1 == f"image_{i}" for i in ids)
    assert all(g.vehicleStats[i].ManufacturerName == "ID:900001" for i in ids)
    assert sorted(g.calls.values()) == sorted(ids)
    assert sorted(g.owned.values()) == sorted(ids)
    assert g.dsfcarsRegister.saveMaxId == 2200


def test_old_plugin_guards_high_profile_flags():
    lua, _ = run(True, cars="return { cars = { [1000] = {host=266, media='X'} } }")
    lua.execute("ProfileSettings.SetVehicleOwned(1000) ProfileSettings.SetVehicleUnlocked(1000)")
    g = lua.globals()
    assert not g.vehicleStats[1000].Selectable
    assert not list(g.calls.values()) and not list(g.owned.values())


def test_package_cars_need_the_plugins_packages():
    """Plugin with [archive] packages loaded: every car is registered (vehicleStats, the
    garage, traffic, its packages_hud.lua entry)."""
    registered, traffic, out, lua = run_packages(asi=True, packages=set(PACKAGE_IDS))
    assert registered == set(PACKAGE_IDS), registered
    assert traffic == set(PACKAGE_IDS), traffic
    stats = lua.globals().vehicleStats
    assert all(stats[i].Selectable for i in PACKAGE_IDS)
    assert stats[1].Picture1 == "dsfforza_p1"
    assert not [line for line in out if "installed cars" in line], out


def test_no_package_car_without_the_plugin():
    """No plugin (no ASI loader, blocked, no patches on this exe): no vehicleStats entry, garage
    card, traffic slot or HUD entry for any package car, and one line that says why."""
    registered, traffic, out, lua = run_packages(asi=False, packages=None)
    assert registered == set(), registered
    assert traffic == set(), traffic
    assert len(lua.globals().dsfcarsRegister.cars) == 0
    lines = [line for line in out if "installed cars" in line]
    assert len(lines) == 1 and "dsfcars.asi is not active: the 4 installed cars are not loaded" in lines[0], out
    assert not [line for line in out if "hud.lua" in line or "vanilla match" in line], out


def test_no_package_car_with_the_plugins_packages_off():
    """Plugin there ([garage] active) but [archive] packages off or not patched: nothing either."""
    registered, traffic, out, _ = run_packages(asi=True, packages=None)
    assert registered == set() and traffic == set(), (registered, traffic)
    lines = [line for line in out if "installed cars" in line]
    assert len(lines) == 1 and "has not loaded the car packages: the 4 installed cars" in lines[0], out


def test_package_cars_the_plugin_left_out_are_not_registered():
    """A package the plugin left out (bad file, ID clash, NONR too big): only that car is missing."""
    registered, traffic, out, _ = run_packages(asi=True, packages={1, 3, 400})
    assert registered == {1, 3, 400} and traffic == {1, 3, 400}, (registered, traffic)
    lines = [line for line in out if "installed cars" in line]
    assert len(lines) == 1 and "has not loaded 1 of the 4 installed cars (IDs 2)" in lines[0], out


def test_ported_lua_cars_need_no_plugin():
    """The in-game tests' merged archive (ported.lua) carries its own models: its cars stay
    registered without the plugin, where package cars aren't."""
    ported_lua = 'return { cars = { [5] = { host = 266, media = "M5", make = "Mmake", model = "M5", year = "2010" } } }'
    registered, traffic, _, _ = run_packages(asi=False, packages=None, ported_lua=ported_lua)
    assert registered == {5} and traffic == {5}, (registered, traffic)


def test_vanilla_match_ignores_non_numeric_vehicle_stats_keys():
    """vanillaMatch must guard type(id) == 'number' before comparing id < 1000 (#1085)."""
    extra = 'vehicleStats["meta"] = { Picture1 = "nissan_370z", Year = 2010 }'
    lua, _ = run(True, cars=ported(2), stats_extra=extra)
    assert lua.globals().vehicleStats[304] is not None
