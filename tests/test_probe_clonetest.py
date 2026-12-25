r"""clonetest.lua against stubbed game APIs (lupa, Lua 5.1): the probe hides the game's UI from
the first spawn on (config.hide_ui), logs what each shot shows ("shot <n>: ..." lines for the
harness's captions), with config.wait_go spawns the first car only once the harness has written
dsfcars\go.lua (issue #305), and places cars after the first at deterministic Atlas road slots
instead of Spawn.Spawn's random lane (issue #311). The game's Lua is 5.1 too: a function with
more than 60 upvalues doesn't load. Offline, under a second.

    uv run python -m tests probe_clonetest
"""

from __future__ import annotations

import itertools
from pathlib import Path

from lupa import lua51

REPO = Path(__file__).resolve().parents[1]
LUA_DIR = REPO / "tools" / "game" / "lua"
BS = chr(92)
LOADER = (
    "return function(src, name) local fn, err = loadstring(src, name) "
    "if not fn then return false, err end return pcall(fn) end"
)
STUBS = """
updates = {}
addUserUpdateFunction = function(name, fn, ticks) updates[name] = fn end
removeUserUpdateFunction = function(name) updates[name] = nil end
vehicleStats = { [266] = { Manufacturer = 1, Model = 2 } }
Menu = { HideUI = 0, ShowHUD = 1 }
zapLevelNow = 7
zapcontroller = { getZapLevel = function(self) return zapLevelNow end }
TrafficSpooler = { RequestMissionVehicle = function(id) end, IsMissionVehicleLoaded = function(id) return true end,
  Busy = function() return false end }
VehicleLodSpooler = { RequestVehicle = function(id) end }
spoolsystem = {}
vehicleManager = { findVehiclesInTraffic = function() return {} end }
GameVehicleResource = {
  created = {},
  create = function(p)
    local h = tonumber(p.Heading) or 0
    local car = {
      model_id = p.Model_Id,
      position = p.Position,
      heading = h,
      matrix = {
        [0] = { x = math.cos(h), y = 0, z = -math.sin(h) },
        [1] = { x = 0, y = 1, z = 0 },
        [2] = { x = math.sin(h), y = 0, z = math.cos(h) },
        [3] = p.Position,
      },
    }
    table.insert(GameVehicleResource.created, { params = p, car = car })
    return car
  end,
  ClearAreaOfVehicles = function() end }
Spawn = { Spawn = function() error("Spawn.Spawn must not be called") end }
localPlayer = { inZap = true, currentVehicle = false, position = { x = 0, y = 0, z = 0 }, cameraMode = "Normal" }
function localPlayer:SetZapLevel() end
function localPlayer:resetCameraMode() end
function localPlayer:ZapIntoVehicle(car) self.currentVehicle = { gameVehicle = car }; self.inZap = false end
"""


def _probe(config: str, go: list[bool] | None = None):
    lua = lua51.LuaRuntime(unpack_returned_tuples=True)
    g = lua.globals()
    out: list[str] = []
    g.print = lambda *a: out.append(" ".join(str(x) for x in a))
    loader = lua.execute(LOADER)

    def user_open(name):
        name = str(name)
        if name == f"dsfcars{BS}config.lua":
            return loader(config, name)
        path = LUA_DIR / name.replace(BS, "/")
        return loader(path.read_text(encoding="utf-8"), name) if path.exists() else (False, "missing")

    g.user_open = user_open
    g.user_fileExists = lambda name: str(name) == f"dsfcars{BS}go.lua" and bool(go and go[0])
    lua.execute(STUBS)
    loaded = user_open(f"dsfcars{BS}clonetest.lua")  # pcall's true, or false and the error
    assert loaded is True, loaded
    return lua, out


def _ticks(lua, n: int) -> None:
    for _ in range(n):
        step = lua.globals().updates["dsfforza_clonetest"]
        if step is None:
            return
        step()


def test_ui_hidden_from_the_first_spawn_and_shot_lines():
    lua, out = _probe("return { ids = { 266 }, hide_ui = true }")
    g = lua.globals()
    _ticks(lua, 30)
    # Still in the Shift overview (zap level 7): no car, and the Shift view keeps its UI.
    assert not any("spawn returned" in line for line in out), out
    assert g.Menu.HideUI == 0 and g.Menu.ShowHUD == 1
    g.zapLevelNow = 1
    _ticks(lua, 4)
    assert any("id 266: PLAYER IS DRIVING IT" in line for line in out), out
    assert g.Menu.HideUI == 1 and g.Menu.ShowHUD == 0
    assert any(line.startswith("[dsfforza] ui hidden (was HideUI=0 ShowHUD=1)") for line in out), out
    # The game shows its HUD again (leaving the Shift view): the per-frame hold puts it back.
    g.Menu.ShowHUD = 1
    g.updates["dsfforza_noui"]()
    assert g.Menu.ShowHUD == 0
    _ticks(lua, 200)
    shots = [line.split(": ", 1)[1] for line in out if line.startswith("[dsfforza] shot ")]
    chase, cockpit = "id=266 probe=266 view=chase phase=chase_view", "id=266 probe=266 view=cockpit phase=cockpit_view"
    assert chase in shots and cockpit in shots and shots.index(chase) < shots.index(cockpit), shots
    assert any("chase view restored (ui flags set back 1 times so far)" in line for line in out), out
    assert any(line == "[dsfforza] done" for line in out), out


def test_ui_kept_without_hide_ui():
    lua, out = _probe("return { ids = { 266 } }")
    g = lua.globals()
    g.zapLevelNow = 1
    _ticks(lua, 8)
    assert any("id 266: PLAYER IS DRIVING IT" in line for line in out), out
    assert g.Menu.HideUI == 0 and g.Menu.ShowHUD == 1
    assert g.updates["dsfforza_noui"] is None


def _go_probe(config: str, go: list[bool]):
    lua, out = _probe(config, go)
    lua.globals().zapLevelNow = 1
    return lua, out


def test_first_car_waits_for_the_harness_go():
    # Issue #305: at street level, the first car is spawned only once the harness writes dsfcars\go.lua.
    go = [False]
    lua, out = _go_probe("return { ids = { 266 }, wait_go = true }", go)
    _ticks(lua, 40)
    assert not any("spawn returned" in line for line in out), out
    go[0] = True
    _ticks(lua, 4)
    assert any("harness go after" in line for line in out), out
    assert any("id 266: PLAYER IS DRIVING IT" in line for line in out), out


def test_no_go_spawns_after_the_timeout():
    lua, out = _go_probe("return { ids = { 266 }, wait_go = true }", [False])
    _ticks(lua, 260)
    assert any("no go from the harness after 240 ticks; spawning anyway" in line for line in out), out
    assert any("id 266: PLAYER IS DRIVING IT" in line for line in out), out


ATLAS_STUB = """
-- Two connected straight road segments heading along (+sin(0.4), 0, +cos(0.4)):
-- road 10: length 60 m from (-819, 78, 1836); road 11: length 200 m continuing from its End,
-- plus a side ramp road 12 turning 90 deg right (must not be picked over straight road 11).
local H = 0.4
local FX, FZ = math.sin(H), math.cos(H)
local LX, LZ = math.cos(H), -math.sin(H)
local R10_X, R10_Y, R10_Z = -819.0, 78.0, 1836.0
local R10_LEN = 60.0
local R11_X, R11_Y, R11_Z = R10_X + FX * R10_LEN, R10_Y, R10_Z + FZ * R10_LEN
local ROADS = {
  [10] = { x = R10_X, y = R10_Y, z = R10_Z, fx = FX, fz = FZ, lx = LX, lz = LZ, len = R10_LEN, w = 14.0, with = 4, against = 0 },
  [11] = { x = R11_X, y = R11_Y, z = R11_Z, fx = FX, fz = FZ, lx = LX, lz = LZ, len = 200.0, w = 14.0, with = 4, against = 0 },
  [12] = { x = R11_X, y = R11_Y, z = R11_Z, fx = -FZ, fz = FX, lx = FX, lz = FZ, len = 80.0, w = 7.0, with = 2, against = 0 },
}
Atlas = {
  ClosestRoadIndexAndDistanceAlong = function(p)
    local bestId, bestDist, bestD2 = nil, 0, math.huge
    for id, r in pairs(ROADS) do
      local dx, dz = p.x - r.x, p.z - r.z
      local along = math.max(0, math.min(r.len, dx * r.fx + dz * r.fz))
      local qx, qz = r.x + r.fx * along, r.z + r.fz * along
      local d2 = (p.x - qx) ^ 2 + (p.z - qz) ^ 2
      if d2 < bestD2 then bestId, bestDist, bestD2 = id, along, d2 end
    end
    return bestId, bestDist
  end,
  RoadLength = function(id) return ROADS[id] and ROADS[id].len or 0 end,
  AverageRoadWidth = function(id) return ROADS[id] and ROADS[id].w or 0 end,
  NumberOfDrivingLanes = function(id, dir)
    local r = ROADS[id]
    if not r then return 0 end
    return dir == "with" and r.with or r.against
  end,
  RoadTransformationAtDistanceAlongAndDistanceAcross = function(id, along, across)
    local r = ROADS[id]
    local a = across or 0
    return {
      [0] = { x = r.lx, y = 0, z = r.lz },
      [1] = { x = 0, y = 1, z = 0 },
      [2] = { x = r.fx, y = 0, z = r.fz },
      [3] = { x = r.x + r.fx * along + r.lx * a, y = r.y, z = r.z + r.fz * along + r.lz * a },
    }
  end,
  TableOfExitsAtExtremityOfRoadIndex = function(id, ext)
    if id == 10 and ext == "End" then
      -- 0-indexed like the game's Atlas binding (atlas.lua:91).
      return { [0] = { roadIndex = 12, extremity = "Start" }, [1] = { roadIndex = 11, extremity = "Start" } }
    end
    return {}
  end,
}
zapcontroller.ZapCameraGetTargetPos = function(self)
  return { x = R10_X, y = R10_Y, z = R10_Z }
end
"""


def _atlas_probe(config: str):
    lua, out = _probe(config)
    lua.execute(ATLAS_STUB)
    lua.globals().zapLevelNow = 1
    return lua, out


def _created_poses(lua):
    created = lua.globals().GameVehicleResource.created
    poses = []
    for i in range(1, len(created) + 1):
        p = created[i].params
        pos = p.Position
        poses.append(
            (
                int(p.Model_Id),
                round(float(pos.x), 4),
                round(float(pos.y), 4),
                round(float(pos.z), 4),
                round(float(p.Heading), 4),
            )
        )
    return poses


def test_deterministic_road_slots_and_segment_transition():
    # Issue #311: four probe cars span road 10 (60 m) onto straight continuation road 11 (not
    # turning ramp 12), and slight idle creep on car 1 does not shift cars 2..4 between runs.
    lua1, out1 = _atlas_probe("return { ids = { 266, 248, 250, 225 } }")
    _ticks(lua1, 300)
    poses1 = _created_poses(lua1)
    assert [p[0] for p in poses1] == [266, 248, 250, 225], (poses1, out1)
    assert any(line == "[dsfforza] done" for line in out1), out1

    lua2, _out2 = _atlas_probe("return { ids = { 266, 248, 250, 225 } }")
    # Let car 1 spawn, then simulate 1.5 m of idle creep before car 2 spawns.
    _ticks(lua2, 10)
    car1 = lua2.globals().localPlayer.currentVehicle.gameVehicle
    car1.position = lua2.eval("{ x = -818.4, y = 78.0, z = 1837.4 }")
    _ticks(lua2, 300)
    poses2 = _created_poses(lua2)
    assert poses1 == poses2, (poses1, poses2)
    # Cars 2..4 align to road heading 0.4 and step 25 m apart (car 4 crosses onto road 11 at dist 15).
    for _, _, _, _, heading in poses1[1:]:
        assert abs(heading - 0.4) < 1e-3, poses1
    for a, b in itertools.pairwise(poses1[1:]):
        dist = ((b[1] - a[1]) ** 2 + (b[3] - a[3]) ** 2) ** 0.5
        assert abs(dist - 25.0) < 0.05, (a, b, dist)
    assert any("id 225: spawning on road 11 dist 15.00" in line for line in out1), out1


def test_reanchors_ahead_after_driving_or_teleport():
    # When car 1 drives past the nominal 25 m slot (e.g. -HoldMph), car 2 spawns 25 m AHEAD of
    # car 1 rather than behind it, so car 2 never hits car 1.
    lua, out = _atlas_probe("return { ids = { 266, 248 }, ahead = { 250, 225 } }")
    _ticks(lua, 10)
    # Move car 1 ~100 m forward along road 11 (past the 25 m slot on road 10).
    lua.execute(
        "local p = Atlas.RoadTransformationAtDistanceAlongAndDistanceAcross(11, 40, 0)[3]; "
        "localPlayer.currentVehicle.gameVehicle.position = p; "
        "localPlayer.currentVehicle.gameVehicle.heading = 0.4; "
        "localPlayer.currentVehicle.gameVehicle.matrix = nil"
    )
    _ticks(lua, 200)
    poses = _created_poses(lua)
    assert [p[0] for p in poses] == [266, 248, 250, 225], (poses, out)
    # Car 2 (248) spawned at road 11 dist 65 (40 + 25), ahead of car 1 at dist 40.
    assert any("id 248: spawning on road 11 dist 65.00" in line for line in out), out
    # AHEAD_IDS (250, 225) spawn 25 m and 50 m ahead of car 2 (dist 90 and 115), never overlapping.
    assert any("id 250: spawning on road 11 dist 90.00" in line for line in out), out
    assert any("id 225: spawning on road 11 dist 115.00" in line for line in out), out


def test_fallback_without_atlas_is_deterministic():
    lua, out = _probe("return { ids = { 266, 248 } }")
    lua.globals().zapLevelNow = 1
    _ticks(lua, 200)
    poses = _created_poses(lua)
    assert [p[0] for p in poses] == [266, 248], (poses, out)
    # Car 1 at (0,0,0) heading 0 -> car 2 at (0,0,25) heading 0 via GameVehicleResource.create.
    assert poses[1] == (248, 0.0, 0.0, 25.0, 0.0), poses


def test_lightstest_finish_cleans_front_copy_and_place_callback():
    """lightstest.lua finish() must delete state.front even when state.rear is nil, and stop placeFrame (#1085)."""
    lua = lua51.LuaRuntime(unpack_returned_tuples=True)
    g = lua.globals()
    g.print = lambda *_a: None
    loader = lua.execute(LOADER)
    sync = [0]

    def user_open(name):
        if str(name) == f"dsfcars{BS}lightsync.lua":
            return True, lua.eval(f"{{ phase = {sync[0]} }}")
        path = LUA_DIR / str(name).replace(BS, "/")
        return loader(path.read_text(encoding="utf-8"), str(name)) if path.exists() else (False, "missing")

    g.user_open = user_open
    lua.execute("""
    updates = {}
    addUserUpdateFunction = function(name, fn) updates[name] = fn end
    removeUserUpdateFunction = function(name) updates[name] = nil end
    vec = { vector = function(x, y, z, w) return { x = x, y = y, z = z, w = w } end }
    setYRotation = function(h)
      return {
        [0] = vec.vector(math.cos(h), 0, -math.sin(h), 0),
        [1] = vec.vector(0, 1, 0, 0),
        [2] = vec.vector(math.sin(h), 0, math.cos(h), 0),
        [3] = vec.vector(0, 0, 0, 1),
      }
    end
    spoolsystem = { IsLocationResident = function() return true end }
    ParkedVehicles = { SetEnabled = function() end }
    spawn_n = 0
    deleted = {}
    GameVehicleResource = {
      setLights = function() end,
      getLightTypeBrightness = function() return 1 end,
      ClearAreaOfVehicles = function() end,
      destroy = function(v) table.insert(deleted, "destroy:" .. v.tag) end,
      create = function()
        spawn_n = spawn_n + 1
        if spawn_n == 1 then return nil end  -- rear copy fails, front copy succeeds
        local v = { tag = "front", delete = function(self) table.insert(deleted, "delete:" .. self.tag) end }
        return v
      end,
    }
    """)
    ok, mod = user_open(f"dsfcars{BS}lightstest.lua")
    assert ok, mod
    # Loading lightstest.lua alone must not register dsfforza_lights_place until start().
    assert g.updates["dsfforza_lights_place"] is None
    player_car = lua.eval("{ position = { x = 0, y = 0, z = 0 } }")
    mod.start(266, player_car, None)
    assert g.updates["dsfforza_lights_place"] is not None
    # Run 90 placeFrame ticks so placement completes and spawns rear (nil) + front (valid).
    for _ in range(95):
        g.updates["dsfforza_lights_place"]()
    sync[0] = -1
    assert mod.step() is True
    assert g.updates["dsfforza_lights_place"] is None
    deleted = list(g.deleted.values())
    assert "delete:front" in deleted or "destroy:front" in deleted, deleted


def test_drawdist_cleanup_removes_callbacks_and_lineup_cars():
    """drawdist.lua M.step() on sync < 0 must remove dsfforza_drawdist and delete lineup cars (#1085)."""
    for mode in ("lineup", "traffic"):
        lua = lua51.LuaRuntime(unpack_returned_tuples=True)
        g = lua.globals()
        g.print = lambda *_a: None
        loader = lua.execute(LOADER)
        sync = [0]

        def user_open(name, _mode=mode, _sync=sync, _lua=lua, _loader=loader):
            s = str(name)
            if s == f"dsfcars{BS}ddconfig.lua":
                return True, _lua.eval(
                    f'{{ mode = "{_mode}", distances = {{ 12, 24 }}, settle = 1, park = 1, travel = 0 }}'
                )
            if s == f"dsfcars{BS}lightsync.lua":
                return True, _lua.eval(f"{{ phase = {_sync[0]} }}")
            path = LUA_DIR / s.replace(BS, "/")
            return _loader(path.read_text(encoding="utf-8"), s) if path.exists() else (False, "missing")

        g.user_open = user_open
        lua.execute("""
        updates = {}
        addUserUpdateFunction = function(name, fn) updates[name] = fn end
        removeUserUpdateFunction = function(name) updates[name] = nil end
        vec = { vector = function(x, y, z, w) return { x = x, y = y, z = z, w = w } end }
        setYRotation = function(h)
          return {
            [0] = vec.vector(math.cos(h), 0, -math.sin(h), 0),
            [1] = vec.vector(0, 1, 0, 0),
            [2] = vec.vector(math.sin(h), 0, math.cos(h), 0),
            [3] = vec.vector(0, 0, 0, 1),
          }
        end
        Imposters = { GetISystems = function() return {} end }
        performance = {
          GetEnableShaderLOD = function() return true end,
          GetLODThreshold = function() return 0 end,
          SetLODThreshold = function() end,
        }
        Sfx = { DRLFlareScale = function() end, DRLFlareTransparency = function() end, DRLFlareBrightness = function() end }
        civilianTraffic = { setTrafficOnOff = function() end }
        ParkedVehicles = { SetEnabled = function() end }
        InterestingVehicleManager = { Enable = function() end }
        deleted = 0
        GameVehicleResource = {
          ClearAreaOfVehicles = function() end,
          setLights = function() end,
          vehiclesInArea = function() return {} end,
          destroy = function() end,
          create = function()
            return { position = vec.vector(0, 0, 0, 1), delete = function() deleted = deleted + 1 end }
          end,
        }
        """)
        ok, mod = user_open(f"dsfcars{BS}drawdist.lua")
        assert ok, mod
        mod.configure({})
        player_car = lua.eval("{ position = vec.vector(0, 0, 0, 1) }")
        mod.start(266, player_car)
        if mode == "lineup":
            assert g.updates["dsfforza_drawdist_pin"] is not None
            assert mod.step() is False  # becomes ready at settle=1
        else:
            assert g.updates["dsfforza_drawdist"] is not None
            g.updates["dsfforza_drawdist"]()  # travel=0, park=1 -> done=true
            assert mod.step() is False  # readyPrinted=true
        sync[0] = -1
        assert mod.step() is True
        assert g.updates["dsfforza_drawdist_pin"] is None, mode
        assert g.updates["dsfforza_drawdist"] is None, mode
        if mode == "lineup":
            assert g.deleted == 2, g.deleted
