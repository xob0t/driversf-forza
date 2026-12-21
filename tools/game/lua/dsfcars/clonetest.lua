-- dsfforza clone test: spools a vehicle ID, spawns it and puts the player in it.
-- Loaded by bootstrap.lua at launchScripts(). Output goes to Driver.log via
-- DriverNGHook's print.
--
-- Per ID, once per session:
--   1. TrafficSpooler.RequestMissionVehicle(id), poll IsMissionVehicleLoaded(id)
--   2. driving: GameVehicleResource.create at a deterministic road-aligned slot
--      ahead along Atlas's road network (fixed lane, anchored to car 1's road)
--      in Shift view (inZap, no car): GameVehicleResource.create it under the
--      Shift camera with SnapToTerrain
--   3. zap the player into it and report what currentVehicle becomes

--
-- Then, for every tested ID:
--   4. log VehicleLodSpooler and spool-system state for N, N+1000, N+2000,
--      before and after VehicleLodSpooler.RequestVehicle(N)
--   5. if config.traffic is set, TrafficSpooler.RequestTrafficVehicles(those
--      IDs) and count model_id among nearby traffic for a while
--
-- Traffic, parked cars and interesting vehicles are off for the whole probe unless
-- config.traffic_on (run-test -Traffic) or config.traffic is set (quietRoad below).

local TEST_IDS = { 304 }      -- the clone; overridden by dsfcars\config.lua (run-test -ProbeIds)
local TRAFFIC_IDS = {}        -- overridden by config.traffic (run-test -TrafficIds); keeps traffic on
local TRAFFIC_ON = false      -- config.traffic_on (run-test -Traffic): leave traffic on, as before 2026-10-29
local AHEAD_IDS = {}          -- spawned in front without zapping, to see the full (traffic) model
local CONFIG_IDS = false      -- true when config.lua set TEST_IDS
local DRIVE_SECONDS = 0       -- config.drive (run-test -DriveSeconds): the harness holds the throttle
                              -- this long in cockpit view; the view lasts longer and speed is logged
local HOLD_MPH = {}           -- config.hold_mph: speeds forced in turn during the cockpit view
local DAMAGE = false          -- config.damage (run-test -Damage): full visual damage in chase view
local DAMAGE_PANELS = false   -- config.damage_panels (run-test -DamagePanels): then open and remove the panels
local DAMAGE_SIDE = false     -- config.damage_side (run-test -DamageSide): localised hits on the -x front corner and door
local GLASS_LADDER = false    -- config.glass_ladder (run-test -GlassLadder): damage in steps during the cockpit
                              -- view, so the cockpit glass shows each crack state (research/cockpit.md)
local VIEWS = {}              -- config.views (run-test -Views): extra views between the chase and cockpit views:
                              -- camera modes ("Bonnet", "Bumper") or fixed cameras on the car ("left", "right",
                              -- "front": the driver's seat seen through the side windows or the windscreen;
                              -- "rear": the tailgate; "exhaust": the tailpipes, low; "wheels": the left side at hub height; "fq": the
                              -- front left wheel from the front three-quarter; "lock": that wheel
                              -- from ahead, for steering in place with run-test -DriveKey Left; "nose": the headlamps; "grille": grille and bonnet;
                              -- "top": the cabin from above the front left).
                              -- A "+lit" suffix ("nose+lit") switches the head lamps on (Headlights, DaytimeRunning) for
                              -- that view, which free roam never does; "+night" puts the scene in the story's dark
                              -- mood (lightstest.lua) with the running lights the game keeps on; views without one
                              -- go back to the game's lamps, running lights only (research/lights-re.md);
                              -- "+hitfront" / "+hitrear" damage the front or rear bumper first (lamps that
                              -- break with it, issue #132), e.g. "nose+night+hitrear"; "+mph<N>" on a fixed
                              -- camera holds the car at N mph through the view and moves the camera with it
                              -- ("wheel+mph60": wheel speed blur, research/wheels.md)
local PALETTE = nil           -- config.palette (run-test -Palette): paint palette entry of the spawned cars
                              -- (Spawn's shaderParams[0], as the game's grid spawns set it, and
                              -- GameVehicleResource.create's ShaderParams, as its vehicle manager does); nil: the game's pick
local DYNO = nil              -- config.dyno (run-test -Dyno): the dyno.lua module, acceleration and braking runs
local LIGHTS = nil            -- config.lights (run-test -Lights): the lightstest.lua module, lamp phases per car
local WAIT_GO = false         -- config.wait_go (run-test): spawn the first car only once the harness writes dsfcars\go.lua
local HIDE_UI = false         -- config.hide_ui (run-test without -Ui): no HUD, prompts or minimap from the first spawn on

do
	local found, config = user_open("dsfcars\\config.lua")
	if found and type(config) == "table" then
		if type(config.ids) == "table" then TEST_IDS, CONFIG_IDS = config.ids, true end
		if type(config.traffic) == "table" then TRAFFIC_IDS, TRAFFIC_ON = config.traffic, true end
		if config.traffic_on then TRAFFIC_ON = true end
		if type(config.ahead) == "table" then AHEAD_IDS = config.ahead end
		if type(config.drive) == "number" then DRIVE_SECONDS = config.drive end
		if type(config.hold_mph) == "table" then HOLD_MPH = config.hold_mph end
		if config.damage then DAMAGE = true end
		if config.damage_panels then DAMAGE_PANELS = true end
		if config.damage_side then DAMAGE_SIDE = true end
		if config.glass_ladder then GLASS_LADDER = true end
		if type(config.views) == "table" then VIEWS = config.views end
		if type(config.palette) == "number" then PALETTE = config.palette end
		if config.hide_ui then HIDE_UI = true end
		if config.wait_go then WAIT_GO = true end
		if config.dyno then
			local loaded, module = user_open("dsfcars\\dyno.lua")
			if loaded and type(module) == "table" then
				DYNO = module
				DYNO.configure(config.dyno)
			else
				print("[dsfforza] dyno.lua did not load: " .. tostring(module))
			end
		end
		if config.lights then
			local loaded, module = user_open("dsfcars\\lightstest.lua")
			if loaded and type(module) == "table" then
				LIGHTS = module
				LIGHTS.configure(config.lights)
				if LIGHTS.trafficOn then TRAFFIC_ON = true end  -- drawdist.lua's traffic mode
			else
				print("[dsfforza] lightstest.lua did not load: " .. tostring(module))
			end
		end
	end
end
local TRAFFIC_TICKS = 160     -- about 80 s of traffic sampling
local SPOOL_PACKAGES = { "dngvehicles", "dngvehicles.sp", "Install\\dngvehicles.sp", "vehicles" }
local SPAWN_DISTANCE = 25
local TICK = 30               -- frames between update calls
local SPOOL_TIMEOUT = 40      -- ticks, about 20 s at 60 fps
local VERIFY_TIMEOUT = 40
local VIEW_TICKS = 26          -- about 13 s per camera view, so a 10 s screenshot catches each
local HOLD_TICKS = 10         -- ticks per forced speed (config.hold_mph)
local MPH = 2.23704           -- m/s -> mph, as the speedometer converts (FUN_00891670)
local LEVEL_TIMEOUT = 120     -- ticks to wait for street-level Shift before trying anyway
local GO_TIMEOUT = 240        -- config.wait_go: ticks to wait for the harness's go before spawning anyway

local function log(message)
	print("[dsfforza] " .. message)
end

-- The HUD, garage and stats screens look vehicles up in the game's Lua table
-- vehicleStats[modelId] (manufacturer badge, name string IDs, pictures, stat
-- bars). A clone has no entry, so the HUD shows other cars' names and badges.
-- Give each clone a copy of its source's entry.
local STATS_SOURCES = { [304] = 266 }
-- A probed car that still has no entry (an archive run without its build's
-- dngvehicles.lua, which register.lua makes the entries from) would show a row
-- of other cars' badges and plates over the screen: it gets a copy of this entry
-- with a blank badge and plate (32: a text " " draws nothing; register.lua's BLANK_GLYPH).
local BLANK_SOURCE = 266
local BLANK_GLYPH = 32

-- Cars built by src/dsfforza/build/port_car.py: dsfcars\ported.lua (written with
-- --install-lua) lists each ported ID with its host. Its IDs become the test
-- IDs unless config.lua sets them.
do
	local found, ported = user_open("dsfcars\\ported.lua")
	if found and type(ported) == "table" and type(ported.cars) == "table" then
		for id, car in pairs(ported.cars) do
			STATS_SOURCES[id] = car.host
		end
		if not CONFIG_IDS and type(ported.ids) == "table" then
			TEST_IDS = ported.ids
		end
		log("ported.lua: " .. #(ported.ids or {}) .. " cars from " .. tostring(ported.archive))
	end
end

local function registerCloneStats()
	if type(vehicleStats) ~= "table" then
		log("vehicleStats not available yet")
		return false
	end
	for clone, source in pairs(STATS_SOURCES) do
		if vehicleStats[clone] == nil and type(vehicleStats[source]) == "table" then
			local entry = {}
			for key, value in pairs(vehicleStats[source]) do
				entry[key] = value
			end
			vehicleStats[clone] = entry
			log(string.format("vehicleStats[%d] copied from [%d]", clone, source))
		end
	end
	for _, list in ipairs({ TEST_IDS, AHEAD_IDS }) do
		for _, id in ipairs(list) do
			if vehicleStats[id] == nil and type(vehicleStats[BLANK_SOURCE]) == "table" then
				local entry = {}
				for key, value in pairs(vehicleStats[BLANK_SOURCE]) do
					entry[key] = value
				end
				entry.Manufacturer, entry.Model = BLANK_GLYPH, BLANK_GLYPH
				entry.ManufacturerName, entry.ModelName = "DSFFORZA", "ID " .. id
				vehicleStats[id] = entry
				log(string.format("vehicleStats[%d]: none; blank badge and plate (copy of [%d])", id, BLANK_SOURCE))
			end
		end
	end
	return true
end

local state = { index = 1, phase = "request", ticks = 0, shot = "start" }  -- shot: the view, for shot captions

local function describe(value)
	if type(value) == "userdata" or type(value) == "table" then
		local ok, text = pcall(tostring, value)
		return type(value) .. ":" .. (ok and text or "?")
	end
	return type(value) .. ":" .. tostring(value)
end

-- currentVehicle is false (not nil) while the player has no car, e.g. in the
-- Shift overview after loading a save.
local function playerVehicle()
	if type(localPlayer) ~= "table" then
		return nil
	end
	local current = localPlayer.currentVehicle
	if type(current) == "table" and current.gameVehicle ~= nil then
		return current.gameVehicle
	end
	return nil
end

-- The paint of a spawned car: nil lets the game pick a palette entry.
local function shaderParams()
	return PALETTE and { [0] = PALETTE } or nil
end

-- Deterministic road-aligned placement for cars after the first (issue #311).
-- Spawn.Spawn{ type = "InFrontOfVehicle" } (Driver.exe 0x6717f0) ignores its
-- `position` ("randomLane", ...) and `heading` fields: 0x7f7a90 collects every
-- lane in the road direction and 0x7f8a50 breaks ties between equally clear
-- lanes via RNG (0x8662a0). Query Atlas for the road centerline and lane count
-- instead, and place each vehicle at a deterministic (road, dist, lane) via
-- GameVehicleResource.create.
local MIN_CLEARANCE = 12      -- metres ahead of the current car required to reuse the anchored slot
local MAX_ANCHOR_SPAN = 200   -- metres: beyond this (long drive, -Dyno/-Lights teleport) re-anchor near the car

local function makePoint(x, y, z)
	local ok, p = pcall(function() return vec.vector(x, y, z, 1) end)
	if ok and p ~= nil then return p end
	return { x = x, y = y, z = z }
end

local function vehicleForward(car)
	local okM, m = pcall(function() return car.matrix end)
	if okM and m ~= nil and m[2] ~= nil then
		local fx, fz = tonumber(m[2].x) or 0, tonumber(m[2].z) or 0
		local n = math.sqrt(fx * fx + fz * fz)
		if n > 1e-4 then return fx / n, fz / n end
	end
	local okH, h = pcall(function() return car.heading end)
	h = (okH and tonumber(h)) or 0
	return math.sin(h), math.cos(h)
end

-- Lateral offset (metres along the road matrix's +x / left axis) for a fixed
-- driving lane in `dir` (+1 "with", -1 "against"). Picks a middle/inner lane so
-- both sides stay clear of barriers and curbs for -Views and -DamageSide.
local function laneAcross(roadIndex, dir)
	local width = Atlas.AverageRoadWidth(roadIndex) or 0
	local nWith = Atlas.NumberOfDrivingLanes(roadIndex, "with") or 0
	local nAgainst = Atlas.NumberOfDrivingLanes(roadIndex, "against") or 0
	local nTotal = nWith + nAgainst
	local nDir = dir > 0 and nWith or nAgainst
	if nTotal <= 0 or width <= 0 or nDir <= 0 then
		return 0, width, nWith, nAgainst
	end
	local laneW = width / nTotal
	local laneIdx = math.floor(nDir / 2)
	local across
	if dir > 0 then
		across = -width * 0.5 + (laneIdx + 0.5) * laneW
	else
		across = width * 0.5 - (laneIdx + 0.5) * laneW
	end
	return across, width, nWith, nAgainst
end

local function roadPose(roadIndex, dist, dir)
	local m = Atlas.RoadTransformationAtDistanceAlongAndDistanceAcross(roadIndex, dist, 0)
	local fx, fz = m[2].x * dir, m[2].z * dir
	local n = math.sqrt(fx * fx + fz * fz)
	if n > 1e-4 then fx, fz = fx / n, fz / n end
	local across, width, nWith, nAgainst = laneAcross(roadIndex, dir)
	local p = m[3]
	local pos = makePoint(p.x + m[0].x * across, p.y + m[0].y * across, p.z + m[0].z * across)
	return {
		road = roadIndex,
		dist = dist,
		dir = dir,
		pos = pos,
		heading = math.atan2(fx, fz),
		fx = fx,
		fz = fz,
		across = across,
		width = width,
		nWith = nWith,
		nAgainst = nAgainst,
	}
end

local function roadAnchorAt(pos, fx, fz)
	local roadIndex, dist = Atlas.ClosestRoadIndexAndDistanceAlong(pos)
	if roadIndex == nil or dist == nil then return nil end
	local m = Atlas.RoadTransformationAtDistanceAlongAndDistanceAcross(roadIndex, dist, 0)
	local dot = fx * m[2].x + fz * m[2].z
	local dir = dot >= 0 and 1 or -1
	return { road = roadIndex, dist = dist, dir = dir }
end

local function advanceRoad(roadIndex, dist, dir, distance)
	local remaining = distance
	for _ = 1, 16 do
		local len = Atlas.RoadLength(roadIndex)
		if not len or len <= 0 then break end
		local target = dist + dir * remaining
		if target >= 0 and target <= len then
			dist = target
			remaining = 0
			break
		end
		local extremity = dir > 0 and "End" or "Start"
		local edgeDist = dir > 0 and len or 0
		remaining = remaining - math.abs(edgeDist - dist)
		local em = Atlas.RoadTransformationAtDistanceAlongAndDistanceAcross(roadIndex, edgeDist, 0)
		local tx, tz = em[2].x * dir, em[2].z * dir
		local exits = Atlas.TableOfExitsAtExtremityOfRoadIndex(roadIndex, extremity)
		local best = nil
		for _, e in pairs(exits or {}) do
			if e.roadIndex ~= nil and e.roadIndex ~= roadIndex then
				local nlen = Atlas.RoadLength(e.roadIndex)
				if nlen and nlen > 0 then
					local ndir = (e.extremity == "Start") and 1 or -1
					local nstart = (e.extremity == "Start") and 0 or nlen
					local nm = Atlas.RoadTransformationAtDistanceAlongAndDistanceAcross(e.roadIndex, nstart, 0)
					local dot = (nm[2].x * ndir) * tx + (nm[2].z * ndir) * tz
					local hasLanes = (Atlas.NumberOfDrivingLanes(e.roadIndex, ndir > 0 and "with" or "against") or 0) > 0
					local better = false
					if best == nil then
						better = true
					elseif hasLanes ~= best.hasLanes then
						better = hasLanes
					elseif dot > best.dot + 1e-4 then
						better = true
					elseif math.abs(dot - best.dot) <= 1e-4 and e.roadIndex < best.road then
						better = true
					end
					if better then
						best = { road = e.roadIndex, dist = nstart, dir = ndir, dot = dot, hasLanes = hasLanes }
					end
				end
			end
		end
		if best == nil then
			dist = edgeDist
			break
		end
		roadIndex, dist, dir = best.road, best.dist, best.dir
	end
	return roadPose(roadIndex, dist, dir)
end

local function spawnInFront(id, playerGameVehicle, slotIndex, useAnchor)
	local stepDistance = SPAWN_DISTANCE * (slotIndex or 1)
	if useAnchor == nil then useAnchor = true end
	local cp = playerGameVehicle.position
	local cfx, cfz = vehicleForward(playerGameVehicle)
	local pose = nil
	if Atlas ~= nil then
		local ok, resolved = pcall(function()
			if Atlas.ClosestRoadIndexAndDistanceAlong == nil then return nil end
			local candidate = nil
			if useAnchor and state.roadAnchor ~= nil then
				local slot = advanceRoad(
					state.roadAnchor.road, state.roadAnchor.dist, state.roadAnchor.dir,
					(state.roadSlot + 1) * stepDistance
				)
				local dx, dz = slot.pos.x - cp.x, slot.pos.z - cp.z
				local ahead = dx * slot.fx + dz * slot.fz
				if ahead >= MIN_CLEARANCE and dx * dx + dz * dz <= MAX_ANCHOR_SPAN * MAX_ANCHOR_SPAN then
					state.roadSlot = state.roadSlot + 1
					candidate = slot
				end
			end
			if candidate == nil then
				local anchor = roadAnchorAt(cp, cfx, cfz)
				if anchor ~= nil then
					candidate = advanceRoad(anchor.road, anchor.dist, anchor.dir, stepDistance)
					if useAnchor then
						state.roadAnchor = { road = candidate.road, dist = candidate.dist, dir = candidate.dir }
						state.roadSlot = 0
					end
				end
			end
			return candidate
		end)
		if ok then
			pose = resolved
		else
			log(string.format("id %d: Atlas road placement failed (%s); using forward offset", id, tostring(resolved)))
		end
	end
	local pos, heading
	if pose ~= nil then
		pos, heading = pose.pos, pose.heading
		log(string.format(
			"id %d: spawning on road %d dist %.2f dir %d (w=%.1f lanes=%d/%d across=%.2f) at (%.2f, %.2f, %.2f) heading %.4f",
			id, pose.road, pose.dist, pose.dir, pose.width, pose.nWith, pose.nAgainst, pose.across,
			pos.x, pos.y, pos.z, heading
		))
	else
		pos = makePoint(cp.x + cfx * stepDistance, cp.y, cp.z + cfz * stepDistance)
		heading = math.atan2(cfx, cfz)
		log(string.format(
			"id %d: spawning %.1f m ahead at (%.2f, %.2f, %.2f) heading %.4f",
			id, stepDistance, pos.x, pos.y, pos.z, heading
		))
	end
	return GameVehicleResource.create({
		SnapToTerrain = true,
		Model_Id = id,
		ShaderParams = shaderParams(),
		Position = pos,
		Heading = heading,
		InitialVelocity = 0,
		DisableHandbrake = false,
		NoOccupants = true,
	})
end

-- zapcontroller.ZapCameraGetTargetPos(): "Will return the position (Vector)
-- of the Zap target" (research/lua-api.tsv). Which object exposes it isn't
-- documented, so try the likely names and log each attempt.
local function zapTargetPosition()
	local candidates = {
		{ "zapcontroller", function() return zapcontroller end },
		{ "zapController", function() return zapController end },
		{ "localPlayer.zapController", function() return localPlayer.zapController end },
		{ "localPlayer.zapcontroller", function() return localPlayer.zapcontroller end },
		{ "localPlayer.zap", function() return localPlayer.zap end },
	}
	for _, candidate in ipairs(candidates) do
		local okGet, object = pcall(candidate[2])
		if okGet and object ~= nil then
			local okCall, position = pcall(function() return object.ZapCameraGetTargetPos(object) end)
			log(string.format("%s is %s; ZapCameraGetTargetPos -> %s %s", candidate[1], describe(object),
				tostring(okCall), describe(position)))
			if okCall and position ~= nil then
				return position
			end
		end
	end
	return nil
end

local function zapLevel()
	local ok, level = pcall(function() return zapcontroller.getZapLevel(zapcontroller) end)
	return ok and tonumber(level) or nil
end

local function spawnUnderCamera(id)
	local position = zapTargetPosition() or localPlayer.position
	log("spawning under the Shift camera at " .. describe(position))
	state.roadAnchor, state.roadSlot = nil, 0
	if Atlas ~= nil then
		local ok, anchor = pcall(function()
			if Atlas.ClosestRoadIndexAndDistanceAlong == nil then return nil end
			return roadAnchorAt(position, 0, 1)
		end)
		if ok and anchor ~= nil then
			state.roadAnchor = anchor
		end
	end
	return GameVehicleResource.create({
		SnapToTerrain = true,
		Model_Id = id,
		-- The game's vehicle manager passes its shaderParams here as ShaderParams (issue #227:
		-- without it the first probed car took a random paint).
		ShaderParams = shaderParams(),
		Position = position,
		Heading = 0,
		InitialVelocity = 0,
		DisableHandbrake = false,
		NoOccupants = true,
	})
end

local function try(fn, ...)
	local ok, value = pcall(fn, ...)
	if ok then return tostring(value) end
	return "err(" .. tostring(value) .. ")"
end

-- Traffic model IDs currently on the road near the player, excluding the
-- player's own car.
local function trafficModels()
	local current = playerVehicle()
	local models, seen = {}, {}
	if current == nil then
		return models
	end
	for _, vehicle in pairs(vehicleManager.findVehiclesInTraffic(current.position, current.heading, 250, {}, 150) or {}) do
		local ok, model = pcall(function() return vehicle.model_id end)
		model = ok and tonumber(model)
		if model and vehicle ~= current and not seen[model] then
			seen[model] = true
			table.insert(models, model)
		end
	end
	return models
end

-- The binding (0x0066E560) reads luaL_checkinteger at stack -2 and a table
-- at -1: RequestTrafficVehicles(count, {ids}). It probably replaces the
-- traffic set, so pass the models already in traffic plus the new IDs.
local function requestTraffic(ids)
	log("CanRequestVehicles -> " .. try(TrafficSpooler.CanRequestVehicles))
	local list = trafficModels()
	for _, id in ipairs(ids) do
		table.insert(list, id)
	end
	log("RequestTrafficVehicles(" .. #list .. ", {" .. table.concat(list, ",") .. "}) -> "
		.. try(TrafficSpooler.RequestTrafficVehicles, #list, list))
end

-- What is resident for a base ID: the VehicleLodSpooler view and, per spool
-- ID (kinds 0, 1, 2 = N, N+1000, N+2000), the mission-vehicle and
-- spool-system views. Package names are guesses; "err" means the call failed.
local function lodReport(label)
	for _, id in ipairs(TEST_IDS) do
		log(string.format("%s: id %d lod vehicle=%s interior=%s exterior=%s", label, id,
			try(VehicleLodSpooler.IsVehicleLoaded, id), try(VehicleLodSpooler.IsInteriorLoaded, id),
			try(VehicleLodSpooler.IsExteriorLoaded, id)))
		for kind = 0, 2 do
			local spoolId = id + kind * 1000
			local parts = {}
			for _, package in ipairs(SPOOL_PACKAGES) do
				table.insert(parts, package .. "=" .. try(spoolsystem.IsEntityLoaded, package, spoolId))
			end
			log(string.format("%s:   spool id %d mission=%s %s", label, spoolId,
				try(TrafficSpooler.IsMissionVehicleLoaded, spoolId), table.concat(parts, " ")))
		end
	end
end

local function trafficSample()
	local current = playerVehicle()
	if current == nil then
		return "no player vehicle"
	end
	local vehicles = vehicleManager.findVehiclesInTraffic(current.position, current.heading, 250, {}, 150) or {}
	local counts, total = {}, 0
	for _, vehicle in pairs(vehicles) do
		local ok, model = pcall(function() return vehicle.model_id end)
		model = ok and tonumber(model) or -1
		counts[model] = (counts[model] or 0) + 1
		total = total + 1
	end
	local parts = {}
	for model, count in pairs(counts) do
		table.insert(parts, model .. "x" .. count)
	end
	table.sort(parts)
	return string.format("%d cars: %s", total, table.concat(parts, " "))
end

-- No traffic for the probe's shots. Each probe car stands still in a live lane (spawned in
-- front of the previous one, or under the Shift camera on the save's road), and traffic rammed
-- it between views, so one archive's shots showed crash damage and the other's didn't (the
-- Shelby GT500 13's rear in run vm2-20261029-061539, PR #218). The same switches as dyno.lua
-- and drawdist.lua; ClearAreaOfVehicles ("non-essential vehicles", so not the player's car)
-- removes the cars already near the new probe car. Damage the probe applies itself
-- (config.damage, +hitfront/+hitrear) is unaffected.
local CLEAR_RADIUS = 150
local trafficOff = false
local function quietRoad(id, car)
	if TRAFFIC_ON then return end
	if not trafficOff then
		trafficOff = true
		local results = {}
		for _, switch in ipairs({
			{ "traffic", function() civilianTraffic.setTrafficOnOff(false) end },
			{ "parked", function() ParkedVehicles.SetEnabled(false) end },
			{ "interesting", function() InterestingVehicleManager.Enable(false) end },
		}) do
			local ok, err = pcall(switch[2])
			table.insert(results, switch[1] .. "=" .. (ok and "off" or tostring(err)))
		end
		log("traffic: " .. table.concat(results, " "))
	end
	if car ~= nil then
		local ok, err = pcall(function() GameVehicleResource.ClearAreaOfVehicles(car.position, CLEAR_RADIUS) end)
		log(string.format("id %d: cleared %d m around the car %s; traffic now %s", id, CLEAR_RADIUS,
			ok and "ok" or tostring(err), trafficSample()))
	end
end

-- config.hide_ui: the screenshots show the car without the game's UI (hint bar, speed box with the
-- car's badge and plate, minimap, progress bar, button prompts), which covered rear plates, lower
-- bumpers and the cockpit's lower corners. Menu.HideUI = 1 is the pause menu's own screenshot mode
-- (gamepausemenu.lua HideMenusForScreenshot: "Menus Master rendering is disabled"), Menu.ShowHUD = 0
-- the free camera's (cameraselection.lua createFreeCam). The game sets ShowHUD back when the player
-- leaves the Shift view (localplayer.lua) and HideUI after a pause, so both are held every frame,
-- from the first spawn on: before it the frontend and the Shift overview keep their menus.
-- The car's own dials are model parts and stay.
local UI_FLAGS = { { "HideUI", 1 }, { "ShowHUD", 0 } }
local uiHidden, uiResets = false, 0
local function holdUiHidden()
	if not uiHidden then return end
	for _, flag in ipairs(UI_FLAGS) do
		local ok, value = pcall(function() return Menu[flag[1]] end)
		if not ok or tonumber(value) ~= flag[2] then
			pcall(function() Menu[flag[1]] = flag[2] end)
			-- HideUI reads back nil (write-only), so it is written every frame and not counted.
			if ok and value ~= nil then uiResets = uiResets + 1 end
		end
	end
end

local function hideUi()
	if not HIDE_UI or uiHidden then return end
	uiHidden = true
	local before = {}
	for _, flag in ipairs(UI_FLAGS) do
		local ok, value = pcall(function() return Menu[flag[1]] end)
		table.insert(before, flag[1] .. "=" .. (ok and tostring(value) or "err"))
	end
	holdUiHidden()
	uiResets = 0
	addUserUpdateFunction("dsfforza_noui", function() pcall(holdUiHidden) end, 1)
	log("ui hidden (was " .. table.concat(before, " ") .. ")")
end

local function uiNote()
	return uiHidden and string.format(" (ui flags set back %d times so far)", uiResets) or ""
end

-- What the screen shows, for the harness's shot captions (run-test.ps1 Save-Shot): the model of the
-- car the player is in and the probe's view (state.shot), as a "shot <n>: ..." line whenever it changes.
-- DriverNGHook opens, appends and closes Driver.log for every line (LoggerImpl.cpp), so the harness
-- reads it right before and after each frame copy.
local shotText, shotSeq = nil, 0
local function logShotState(id)
	local model = nil
	local car = playerVehicle()
	if car ~= nil then
		local ok, value = pcall(function() return car.model_id end)
		model = ok and tonumber(value) or nil
	end
	local text = string.format("id=%s probe=%s view=%s phase=%s", tostring(model or ""), tostring(id or ""),
		state.shot, state.phase)
	if text == shotText then return end
	shotText, shotSeq = text, shotSeq + 1
	log("shot " .. shotSeq .. ": " .. text)
end

-- gameVehicle.speed is m/s (game scripts set 17.88 for 40 mph).
local function vehicleSpeed()
	local current = playerVehicle()
	if current == nil then return nil end
	local ok, speed = pcall(function() return current.speed end)
	return ok and tonumber(speed) or nil
end

-- Forced speed for config.hold_mph, applied every frame by its own update function.
local holdTarget = nil
local function holdSpeed()
	if holdTarget == nil then return end
	local current = playerVehicle()
	if current ~= nil then
		pcall(function() current.speed = holdTarget / MPH end)
	end
end

-- config.glass_ladder: cockpit-view ticks -> damage step. Clean first, then
-- GameVehicleResource.applyDamage on the front (health damage; whether it
-- raises the glass crack state is what the ladder finds out), then
-- fullVisualDamage. Each step is logged with its tick so screenshots match.
local GLASS_STEPS = {
	[8] = { "applyDamage", 0.25 },
	[16] = { "applyDamage", 0.5 },
	[24] = { "applyDamage", 1.0 },
	[32] = { "fullVisualDamage" },
}
local GLASS_LADDER_TICKS = 42

local function glassStep(id, car, step)
	local ok, err
	if step[1] == "fullVisualDamage" then
		ok, err = pcall(GameVehicleResource.fullVisualDamage, car)
		if not ok then ok, err = pcall(GameVehicleResource.fullVisualDamage, { gameVehicle = car }) end
	else
		ok, err = pcall(GameVehicleResource.applyDamage, { gameVehicle = car, damage = step[2],
			location = vec.vector(0, 1.0, 2.0, 1), overridePlayerOnlyDamage = true })
	end
	log(string.format("id %d: glass ladder t%d %s %s: %s", id, state.ticks, step[1], tostring(step[2] or ""),
		ok and "ok" or tostring(err)))
end

local function cockpitTicks()
	local ticks = VIEW_TICKS
	if GLASS_LADDER then ticks = math.max(ticks, GLASS_LADDER_TICKS) end
	if DRIVE_SECONDS > 0 then ticks = math.max(ticks, DRIVE_SECONDS * 2 + 10) end
	if #HOLD_MPH > 0 then ticks = math.max(ticks, #HOLD_MPH * HOLD_TICKS + 4) end
	return ticks
end

-- config.wait_go: the first car is spawned only once the harness has done pressing Up (which
-- drove a car already spawned) and starts its shots: it writes dsfcars\go.lua. Before, the first
-- car's chase view and -Views were over before the first screenshot (issue #305). After GO_TIMEOUT
-- ticks in wait_level the probe goes on without it.
local function harnessGo()
	if not WAIT_GO or state.go then return true end
	local ok, found = pcall(user_fileExists, "dsfcars\\go.lua")
	if ok and found then
		log(string.format("harness go after %d ticks (zap level %s)", state.ticks, tostring(zapLevel())))
	elseif state.ticks >= GO_TIMEOUT then
		log(string.format("no go from the harness after %d ticks; spawning anyway", state.ticks))
	else
		return false
	end
	state.go = true
	return true
end

local function nextId()
	state.index, state.phase, state.ticks = state.index + 1, "request", 0
end

-- config.damage: crush each car fully a few ticks into its chase view (research/damage.md).
local DAMAGE_TICK = 6
local function damageCar(id, car)
	local ok, err = pcall(GameVehicleResource.fullVisualDamage, car)
	if not ok then
		ok, err = pcall(GameVehicleResource.fullVisualDamage, { gameVehicle = car })
	end
	log(string.format("id %d: fullVisualDamage %s", id, ok and "ok" or tostring(err)))
end

-- config.damage_panels: after the crush, swing every panel open, then knock them all off, so the
-- 3 s screenshots show the crushed car, the open bonnet/boot and the bare engine bay (research/damage.md).
local PANEL_STAGES = { [12] = "forceOpenPanels", [18] = "removeAllPanels" }
local function panelStage(id, car, name)
	local ok, err = pcall(GameVehicleResource[name], { gameVehicle = car })
	if not ok then
		ok, err = pcall(GameVehicleResource[name], car)
	end
	log(string.format("id %d: %s %s", id, name, ok and "ok" or tostring(err)))
end

-- config.damage_side: GameVehicleResource.applyDamage at points on the car's -x side (its right; the
-- front wing, then the door), so panels get different damage amounts as in a real side impact
-- (fullVisualDamage crushes every panel alike; research/damage.md, seam gaps). The chase camera
-- only sees the car's back, so a parked copy of the model is placed SIDE_AHEAD m ahead and
-- SIDE_LATERAL m to the side (it lands on the left), turned a quarter turn so one side faces the
-- camera, and the hits go to the copy's camera-facing side (SIDE_COPY). Hitting the player's car
-- as well sent the game to the Shift view for most of the chase shots.
local SIDE_STAGES = {
	[4] = { 1.0, -1.0, 0.4, 1.3 },
	[8] = { 1.0, -1.0, 0.4, 0.3 },
	[12] = { 1.0, -1.0, 0.4, 1.0 },
}
local SIDE_AHEAD, SIDE_LATERAL = 9.0, 3.0
-- Hits on the copy, in car space on its camera-facing (+x) side: front wing, door, rear quarter.
-- applyDamage's location is car space: world points beside the copy (run host-20261024-002829)
-- barely marked it, car-space points crushed the near front corner (host-20261024-002016).
local SIDE_COPY = { [4] = { 1.0, 1.0, 0.4, 1.3 }, [8] = { 1.0, 1.0, 0.4, 0.2 }, [12] = { 1.0, 1.0, 0.4, -0.8 } }
local sideCopy = nil
local function sideHit(id, car, hit, what)
	local ok, err = pcall(GameVehicleResource.applyDamage, { gameVehicle = car, damage = hit[1],
		location = vec.vector(hit[2], hit[3], hit[4], 1), overridePlayerOnlyDamage = true })
	log(string.format("id %d: applyDamage %.2f at (%.1f, %.1f, %.1f) on the %s t%d %s", id, hit[1], hit[2], hit[3],
		hit[4], what, state.ticks, ok and "ok" or tostring(err)))
end

local function spawnSideCopy(id, car)
	local ok, copy = pcall(function()
		local m0 = car.matrix
		local h = math.atan2(m0[2].x, m0[2].z)
		local fx, fz = math.sin(h), math.cos(h)
		local rx, rz = math.cos(h), -math.sin(h)
		local p = m0[3]
		local hc = h + math.pi / 2  -- the copy's right (-x) then points back at the camera
		local pos = vec.vector(p.x + fx * SIDE_AHEAD + rx * SIDE_LATERAL, p.y + 0.5,
			p.z + fz * SIDE_AHEAD + rz * SIDE_LATERAL, 1)
		local c = GameVehicleResource.create({
			SnapToTerrain = true, Model_Id = id, ShaderParams = shaderParams(), NoOccupants = true,
			InitialVelocity = 0, Position = pos, Heading = vec.vector(math.sin(hc), 0, math.cos(hc), 0),
		})
		pcall(function()
			local m = setYRotation(hc)
			m[3] = pos
			c.matrix = m
			c.velocity = vec.vector(0, 0, 0, 0)
		end)
		return c
	end)
	log(string.format("id %d: side copy %s", id, ok and describe(copy) or tostring(copy)))
	return ok and copy or nil
end

local function removeSideCopy()
	if sideCopy ~= nil then
		pcall(function() sideCopy:delete() end)
		pcall(GameVehicleResource.destroy, sideCopy)
		sideCopy = nil
	end
end

-- config.views: each extra view lasts this many ticks.
local EXTRA_VIEW_TICKS = 12
-- Fixed cameras in the car's frame (+x its left, +y up from the ground, +z forward): from, at.
-- They look at the driver's seat (left-hand drive at +x, right-hand drive at -x).
local FIXED_VIEWS = {
	left = { { 2.4, 1.9, 0.1 }, { 0.3, 0.95, 0.25 } },
	right = { { -2.4, 1.9, 0.1 }, { -0.3, 0.95, 0.25 } },
	front = { { 0.0, 1.6, 3.4 }, { 0.0, 0.95, 0.1 } },
	-- The tailgate from behind and a little to the left (badges, lamps), and the car's
	-- left side at hub height (both left wheels).
	rear = { { 0.8, 1.5, -5.0 }, { 0.0, 0.85, -1.8 } },
	-- The nose from ahead and a little to the left, close: headlamp lenses and what lies behind them.
	nose = { { 1.3, 1.2, 4.4 }, { 0.1, 0.65, 1.9 } },
	-- The front three-quarter at bonnet height, farther back: grille, bonnet scoop, front trims.
	grille = { { 2.0, 1.3, 5.6 }, { 0.0, 0.6, 1.7 } },
	-- The tailpipes from behind, low and close: exhaust smoke at idle (src/dsfforza/convert/exhaust.py).
	exhaust = { { 0.7, 0.75, -4.4 }, { 0.0, 0.3, -2.0 } },
	wheels = { { 3.6, 0.6, 0.0 }, { 0.6, 0.35, 0.0 } },
	-- The front left wheel from its side, close: the rim face (wheel speed blur with "+mph<N>").
	wheel = { { 2.5, 0.5, 1.3 }, { 0.75, 0.35, 1.3 } },
	-- Wheel clearance (research/wheels.md): the front left wheel in its arch from the front
	-- three-quarter, and from ahead at hub height (the tyre swept by the steering).
	fq = { { 2.9, 1.1, 3.9 }, { 0.6, 0.4, 1.1 } },
	lock = { { 1.3, 0.55, 4.2 }, { 0.8, 0.35, 1.3 } },
	-- The rear deck from above and behind, as the high chase camera sees it: a mid-engined
	-- car's engine through its cover window (the F50's, issue #299).
	deck = { { 0.0, 2.9, -3.4 }, { 0.0, 0.8, -0.9 } },
	-- The cabin from above the front left, steeply down through the windscreen and side window,
	-- as a free or cinematic camera sees it: the console and floors the exterior entry draws (#572).
	top = { { 1.6, 3.6, 2.0 }, { 0.0, 0.5, 0.0 } },
}
local fixedCamera = nil
local followView = nil        -- "+mph<N>" views: { car, view } the camera follows every frame
local viewHold = false        -- the view set holdTarget (cleared with the camera)

-- A camera matrix at p looking at t (world vectors). Cameras look down -z (debug.lua's
-- printCamLookFrom: lookAt = matrix[3] - matrix[2] * 5); rows are x, y, z, position.
-- Built on a setYRotation matrix with its rows replaced (a vec.matrix of 16 numbers put
-- the camera at the world origin, run vm-20261024-050134).
local function lookMatrix(p, t)
	local dx, dy, dz = t.x - p.x, t.y - p.y, t.z - p.z
	local n = math.sqrt(dx * dx + dy * dy + dz * dz)
	local zx, zy, zz = -dx / n, -dy / n, -dz / n
	local xx, xz = zz, -zx
	n = math.sqrt(xx * xx + xz * xz)
	xx, xz = xx / n, xz / n
	local m = setYRotation(math.atan2(-dx, -dz))
	m[0] = vec.vector(xx, 0, xz, 0)
	m[1] = vec.vector(zy * xz, zz * xx - zx * xz, -zy * xx, 0)
	m[2] = vec.vector(zx, zy, zz, 0)
	m[3] = p
	return m
end

local function carPoint(m, v)
	return m[3] + m[0] * v[1] + m[1] * v[2] + m[2] * v[3]
end

-- The game camera's position and view direction in the car's model space (rows of the
-- car matrix are its x, y, z axes), logged so camera parameters can be checked against
-- the model (research/cockpit.md, "Cameras").
local function logCameraInCar(id, car, label)
	local ok, err = pcall(function()
		local cm, m = game_camera.matrix, car.matrix
		local function loc(v, w)
			local out = {}
			for i = 0, 2 do
				local r = m[i]
				local n = r.x * r.x + r.y * r.y + r.z * r.z
				out[i + 1] = (v.x * r.x + v.y * r.y + v.z * r.z) / n
			end
			return out
		end
		local d = cm[3] - m[3]
		local p = loc(d)
		local f = loc(cm[2] * -1)
		log(string.format("id %d: %s camera in car (%.3f, %.3f, %.3f) looking (%.3f, %.3f, %.3f)", id, label,
			p[1], p[2], p[3], f[1], f[2], f[3]))
	end)
	if not ok then log(string.format("id %d: %s camera in car: %s", id, label, tostring(err))) end
end

-- The car's pose against the ground (research/wheels.md, "Wheel clearance"): the car matrix
-- (rows x, y, z, position) and the ground height under points of the car's frame
-- (+x left, +z forward, y = 0 the frame's origin height), so the body's height over the road
-- at rest can be compared with the hub table offline (src/dsfforza/convert/wheel_clearance.py).
local REST_POINTS = { { 0, 0 }, { 0.8, 1.4 }, { -0.8, 1.4 }, { 0.8, -1.4 }, { -0.8, -1.4 }, { 0, 2.0 }, { 0, -2.0 } }
-- performance.GetTerrainHeight returns -500 on the roads (run vm-20261025-064019); Atlas.GetGroundInfo
-- "returns surface height and normal at a given point".
local function groundAt(p)
	local ok, h, n = pcall(function() return Atlas.GetGroundInfo(p) end)
	if not ok then
		ok, h, n = pcall(function() return Atlas:GetGroundInfo(p) end)
	end
	if ok and h ~= nil then
		if tonumber(h) then return tonumber(h), "atlas" end
		local okY, y = pcall(function() return h.y end)
		if okY and tonumber(y) then return tonumber(y), "atlas.y" end
		local okH, y2 = pcall(function() return h.height or h[1] end)
		if okH and tonumber(y2) then return tonumber(y2), "atlas.h" end
		return nil, "atlas " .. describe(h) .. " " .. describe(n)
	end
	return nil, "atlas failed (" .. tostring(h) .. ")"
end

-- GameVehicleResource.getSnappedPredictedPosition: "the predicted position at a time in seconds,
-- snapped to the ground", for the car itself at t = 0.
local function snappedPosition(car)
	local tries = {
		function() return GameVehicleResource.getSnappedPredictedPosition(car, 0) end,
		function() return GameVehicleResource.getSnappedPredictedPosition({ gameVehicle = car, time = 0 }) end,
		function() return car:getSnappedPredictedPosition(0) end,
	}
	for k, fn in ipairs(tries) do
		local ok, p = pcall(fn)
		if ok and p ~= nil then
			local okY, y = pcall(function() return p.y end)
			if okY and tonumber(y) then return string.format("form%d %.4f %.4f %.4f", k, p.x, p.y, p.z) end
			return string.format("form%d %s", k, describe(p))
		elseif not ok and k == #tries then
			return "failed (" .. tostring(p) .. ")"
		end
	end
	return "nil"
end

local function logRestPose(id, car, label)
	local ok, err = pcall(function()
		local m = car.matrix
		local rows = {}
		for i = 0, 3 do
			table.insert(rows, string.format("%.4f %.4f %.4f", m[i].x, m[i].y, m[i].z))
		end
		local parts, how = {}, nil
		for _, xz in ipairs(REST_POINTS) do
			local p = m[3] + m[0] * xz[1] + m[2] * xz[2]
			local h, kind = groundAt(vec.vector(p.x, p.y + 2.0, p.z, 1))
			how = kind
			table.insert(parts, string.format("%.2f,%.2f:%s", xz[1], xz[2], h and string.format("%.4f", h) or "?"))
		end
		log(string.format("id %d: rest %s matrix %s ground(%s) %s snapped %s speed %s", id, label,
			table.concat(rows, " | "), tostring(how), table.concat(parts, " "), snappedPosition(car),
			tostring(vehicleSpeed())))
	end)
	if not ok then log(string.format("id %d: rest %s: %s", id, label, tostring(err))) end
end

-- "+mph<N>" views: the fixed camera keeps its place in the car's frame while the car moves.
local function followCamera()
	if followView == nil or fixedCamera == nil then return end
	local m = followView.car.matrix
	fixedCamera.matrix = lookMatrix(carPoint(m, followView.view[1]), carPoint(m, followView.view[2]))
end

local function endFixedCamera()
	followView = nil
	if viewHold then
		holdTarget, viewHold = nil, false
	end
	if fixedCamera ~= nil then
		pcall(function()
			CameraSystem.EnableLuaDebugCameras(false)
			game_camera.viewport = 0
			fixedCamera:delete()
		end)
		fixedCamera = nil
	end
end

-- Lit views: "<view>+lit" and "<view>+night" (config.views). lightstest.lua
-- holds the lamp switch and the dark mood; loaded on first use.
local lampModule = nil
local lampMode = nil
local function setViewLamps(id, car, mode)
	if mode == lampMode then return end
	if lampModule == nil then
		lampModule = LIGHTS
		if lampModule == nil then
			local loaded, module = user_open("dsfcars\\lightstest.lua")
			lampModule = (loaded and type(module) == "table") and module or false
		end
	end
	if not lampModule or not lampModule.setLights then
		log(string.format("id %d: lamps %s: lightstest.lua did not load", id, tostring(mode)))
		return
	end
	lampMode = mode
	lampModule.setLights(car, { All = false, Headlights = mode == "lit", DaytimeRunning = true })
	lampModule.setDark(mode == "night")
	log(string.format("id %d: lamps %s", id, mode or "running"))
end

-- Switch to extra view `name`: a camera mode, or a fixed camera made the way
-- cameraselection.lua's createFreeCam makes the debug free camera.
-- "+hitfront" / "+hitrear" in a view: GameVehicleResource.applyDamage on the front or rear
-- bumper (car space, as SIDE_COPY) before the view is shot, so lamps that break with that end's
-- panels go dark (issue #132). The damage stays for the views after it.
local HITS = { hitfront = { 0.3, 0.0, 0.5, 2.2 }, hitrear = { 0.3, 0.0, 0.5, -2.2 } }  -- 1.0 wrecked the car (Shift view)

local function showView(id, car, name)
	endFixedCamera()
	local mode
	name, mode = string.match(name, "^([^+]*)%+?(.*)$")
	for hit, where in pairs(HITS) do
		if string.find(mode, hit, 1, true) then
			local ok, err = pcall(GameVehicleResource.applyDamage, { gameVehicle = car, damage = where[1],
				location = vec.vector(where[2], where[3], where[4], 1), overridePlayerOnlyDamage = true })
			log(string.format("id %d: %s applyDamage %.1f at (%.1f, %.1f, %.1f) %s", id, hit, where[1], where[2],
				where[3], where[4], ok and "ok" or tostring(err)))
			mode = string.gsub(mode, "%+?" .. hit, "")
		end
	end
	local mph = tonumber(string.match(mode, "mph(%d+)"))
	mode = string.gsub(mode, "%+?mph%d+", "")
	mode = string.gsub(mode, "^%+", "")
	if mode == "" then mode = nil end
	if mode ~= nil or lampMode ~= nil then setViewLamps(id, car, mode) end
	local ok, err
	if FIXED_VIEWS[name] then
		ok, err = pcall(function()
			localPlayer.cameraMode = "Normal"
			localPlayer:resetCameraMode()
			local m = car.matrix
			local view = FIXED_VIEWS[name]
			local from, at = carPoint(m, view[1]), carPoint(m, view[2])
			fixedCamera = CameraSystem.CreateCamera()
			fixedCamera.matrix = lookMatrix(from, at)
			log(string.format("id %d: camera %s at (%.2f, %.2f, %.2f) towards (%.2f, %.2f, %.2f)", id, name,
				from.x, from.y, from.z, at.x, at.y, at.z))
			game_camera.viewport = nil
			fixedCamera.viewport = 0
			CameraSystem.EnableLuaDebugCameras(true)
			if mph ~= nil then
				followView, holdTarget, viewHold = { car = car, view = view }, mph, true
				log(string.format("id %d: holding %d mph, camera following", id, mph))
			end
		end)
	else
		ok, err = pcall(function()
			localPlayer.cameraMode = name
			localPlayer:resetCameraMode()
		end)
	end
	state.shot = name .. (mode and "+" .. mode or "") .. (mph and "+mph" .. mph or "")
	log(string.format("id %d: view %s %s (cameraMode %s)", id, name, ok and "on" or ("failed: " .. tostring(err)),
		tostring(localPlayer.cameraMode)))
end

local function step()
	local id = TEST_IDS[state.index]
	state.ticks = state.ticks + 1
	if DAMAGE_SIDE and id ~= nil and state.phase == "chase_view" then
		-- Hold the player's car still (a car spawned in front of a moving one keeps rolling and
		-- the chase camera leaves the copy behind, run host-20261024-003745).
		pcall(function() state.spawned.velocity = vec.vector(0, 0, 0, 0) end)
		if state.ticks == 2 then
			removeSideCopy()
			sideCopy = spawnSideCopy(id, state.spawned)
		end
		if SIDE_COPY[state.ticks] then
			if sideCopy ~= nil then
				sideHit(id, sideCopy, SIDE_COPY[state.ticks], "copy")
				local ok, p = pcall(function() return sideCopy.matrix[3] end)
				local okc, q = pcall(function() return state.spawned.matrix[3] end)
				if ok and okc then
					log(string.format("id %d: copy at (%.1f, %.1f, %.1f), car at (%.1f, %.1f, %.1f)", id, p.x, p.y, p.z,
						q.x, q.y, q.z))
				end
			else
				-- No copy: hit the player's car (the chase camera then sees only its back).
				sideHit(id, state.spawned, SIDE_STAGES[state.ticks], "car")
			end
		end
	end
	if id ~= nil and state.spawned ~= nil and state.phase == "chase_view" and (state.ticks == 12 or state.ticks == 20) then
		logRestPose(id, state.spawned, "t" .. state.ticks)
	end
	if #VIEWS > 0 and id ~= nil and state.spawned ~= nil and not viewHold
		and (state.phase == "chase_view" or state.phase == "extra_view") then
		-- Hold the car still for the fixed views: a car spawned in front of a moving one keeps
		-- rolling out of the fixed cameras (the Crossfire in runs vm-20261025-075152, -075859).
		pcall(function() state.spawned.velocity = vec.vector(0, 0, 0, 0) end)
	end
	if #VIEWS > 0 and id ~= nil and state.spawned ~= nil then
		if state.phase == "chase_view" and state.ticks == VIEW_TICKS - 1 then
			logCameraInCar(id, state.spawned, "Normal")
		elseif state.phase == "extra_view" and state.ticks == EXTRA_VIEW_TICKS - 1
			and not FIXED_VIEWS[string.match(VIEWS[state.view], "^[^+]*")] then
			logCameraInCar(id, state.spawned, VIEWS[state.view])
		elseif state.phase == "cockpit_view" and state.ticks == 6 then
			logCameraInCar(id, state.spawned, "DriverEye")
		end
	end
	if viewHold and id ~= nil and state.phase == "extra_view" and state.ticks % 2 == 0 then
		local speed = vehicleSpeed()
		log(string.format("id %d: view t%d speed %s", id, state.ticks,
			speed and string.format("%.2f m/s %.1f mph", speed, speed * MPH) or "?"))
	end
	if DAMAGE and id ~= nil and state.phase == "chase_view" and state.ticks == DAMAGE_TICK then
		damageCar(id, state.spawned)
	end
	if DAMAGE_PANELS and id ~= nil and state.phase == "chase_view" and PANEL_STAGES[state.ticks] then
		panelStage(id, state.spawned, PANEL_STAGES[state.ticks])
	end
	if id == nil then
		-- All IDs spawned: LOD report, then the optional traffic test.
		if state.phase == "request" then
			for i, ahead in ipairs(AHEAD_IDS) do
				local current = playerVehicle()
				if current ~= nil then
					local ok, spawned = pcall(spawnInFront, ahead, current, i, false)
					log(string.format("ahead id %d: spawned %s", ahead, ok and describe(spawned) or tostring(spawned)))
				end
			end
			lodReport("after spawns")
			for _, base in ipairs(TEST_IDS) do
				pcall(VehicleLodSpooler.RequestVehicle, base)
			end
			state.phase, state.ticks = "lod_wait", 0
		elseif state.phase == "lod_wait" and state.ticks >= 20 then
			lodReport("after RequestVehicle")
			if #TRAFFIC_IDS > 0 then
				log("traffic before request: " .. trafficSample())
				requestTraffic(TRAFFIC_IDS)
				state.phase, state.ticks = "traffic", 0
			else
				state.phase = "done"
			end
		elseif state.phase == "traffic" then
			if state.ticks % 20 == 0 then
				log(string.format("traffic t%d (all loaded %s): %s", state.ticks,
					try(TrafficSpooler.AllTrafficVehiclesLoaded), trafficSample()))
			end
			if state.ticks >= TRAFFIC_TICKS then
				state.phase = "done"
			end
		elseif state.phase == "done" then
			log("done")
			removeUserUpdateFunction("dsfforza_clonetest")
		end
		return
	end

	if state.phase == "request" then
		if type(localPlayer) ~= "table" then
			return
		end
		if not state.statsRegistered then
			state.statsRegistered = registerCloneStats()
		end
		log(string.format("id %d: requesting (loaded before: %s, inZap: %s, vehicle: %s)", id,
			tostring(TrafficSpooler.IsMissionVehicleLoaded(id)), tostring(localPlayer.inZap),
			describe(localPlayer.currentVehicle)))
		TrafficSpooler.RequestMissionVehicle(id)
		state.phase, state.ticks = "wait_spool", 0
	elseif state.phase == "wait_spool" then
		if TrafficSpooler.IsMissionVehicleLoaded(id) then
			log(string.format("id %d: spooled after %d ticks", id, state.ticks))
			state.phase, state.ticks = "wait_level", 0
		elseif state.ticks >= SPOOL_TIMEOUT then
			-- Spooler still busy: it is behind (a slow VM session, research/in-game-tests.md "Slow VM
			-- sessions"); idle: the request itself didn't take.
			log(string.format("id %d: NOT spooled after %d ticks; skipping (spooler busy %s)", id, state.ticks,
				try(TrafficSpooler.Busy)))
			nextId()
		end
	elseif state.phase == "wait_level" then
		-- A loaded save starts in the Shift overview, where the city under the
		-- cursor isn't simulated; wait until the camera is down at street level
		-- (the harness presses Up) or the player has a car.
		-- config.wait_go: and until the harness says go (harnessGo).
		local level = zapLevel()
		if state.ticks % 4 == 1 then
			log(string.format("zap level %s, inZap %s", tostring(level), tostring(localPlayer.inZap)))
		end
		if (playerVehicle() ~= nil or (level ~= nil and level <= 1) or state.ticks >= LEVEL_TIMEOUT) and harnessGo() then
			state.phase, state.ticks = "spawn", 0
		end
	elseif state.phase == "spawn" then
		quietRoad(id, nil)
		hideUi()
		local current = playerVehicle()
		local spawned
		if current ~= nil then
			spawned = spawnInFront(id, current)
		elseif localPlayer.inZap then
			spawned = spawnUnderCamera(id)
		else
			return -- in a cutscene or between states; try again next tick
		end
		log(string.format("id %d: spawn returned %s", id, describe(spawned)))
		if spawned == nil then
			nextId()
			return
		end
		state.previous, state.spawned = current, spawned
		localPlayer:SetZapLevel(1, nil, false, { forcedOut = true })
		localPlayer:ZapIntoVehicle(spawned, false, false, false, nil, { disableZapFlash = true })
		log(string.format("id %d: zapping into it", id))
		state.shot = "zap"
		state.phase, state.ticks = "verify", 0
	elseif state.phase == "verify" then
		local current = playerVehicle()
		if current ~= nil and current == state.spawned then
			log(string.format("id %d: PLAYER IS DRIVING IT after %d ticks (inZap: %s)", id, state.ticks,
				tostring(localPlayer.inZap)))
			quietRoad(id, current)
			state.phase, state.ticks = "chase_view", 0
			state.shot = "chase"
			if DYNO then
				DYNO.start(id, current, state.previous)
				state.phase, state.shot = "dyno", "dyno"
			elseif LIGHTS then
				LIGHTS.start(id, current, state.previous)
				state.phase, state.shot = "lights", "lights"
			end
		elseif state.ticks >= VERIFY_TIMEOUT then
			log(string.format("id %d: zap not confirmed after %d ticks (vehicle: %s, inZap: %s)", id,
				state.ticks, describe(localPlayer.currentVehicle), tostring(localPlayer.inZap)))
			nextId()
		end
	elseif state.phase == "dyno" then
		if DYNO.step() then nextId() end
	elseif state.phase == "lights" then
		if LIGHTS.step() then nextId() end
	elseif state.phase == "chase_view" and state.ticks >= VIEW_TICKS and #VIEWS > 0 then
		removeSideCopy()
		state.view = 1
		showView(id, state.spawned, VIEWS[1])
		state.phase, state.ticks = "extra_view", 0
	elseif state.phase == "extra_view" and state.ticks >= EXTRA_VIEW_TICKS and state.view < #VIEWS then
		state.view = state.view + 1
		showView(id, state.spawned, VIEWS[state.view])
		state.ticks = 0
	elseif (state.phase == "chase_view" and state.ticks >= VIEW_TICKS)
		or (state.phase == "extra_view" and state.ticks >= EXTRA_VIEW_TICKS) then
		endFixedCamera()
		if lampMode ~= nil then setViewLamps(id, state.spawned, nil) end
		-- Cockpit camera, the way challengeracelogic.lua forces it.
		local ok, err = pcall(function()
			localPlayer.cameraMode = "DriverEye"
			localPlayer:resetCameraMode()
		end)
		state.shot = "cockpit"
		log(string.format("id %d: cockpit view %s (cameraMode %s)", id, ok and "on" or ("failed: " .. tostring(err)),
			tostring(localPlayer.cameraMode)))
		removeSideCopy()
		state.phase, state.ticks = "cockpit_view", 0
	elseif state.phase == "cockpit_view" and state.ticks < cockpitTicks() then
		if GLASS_LADDER and GLASS_STEPS[state.ticks] then
			glassStep(id, state.spawned, GLASS_STEPS[state.ticks])
		end
		if #HOLD_MPH > 0 then
			local step = math.floor((state.ticks - 1) / HOLD_TICKS) + 1
			local target = HOLD_MPH[step]
			if target ~= holdTarget then
				holdTarget = target
				log(string.format("id %d: holding %s mph", id, tostring(target)))
			end
		end
		if (DRIVE_SECONDS > 0 or #HOLD_MPH > 0) and state.ticks % 2 == 0 then
			local speed = vehicleSpeed()
			log(string.format("id %d: cockpit t%d speed %s", id, state.ticks,
				speed and string.format("%.2f m/s %.1f mph", speed, speed * MPH) or "?"))
		end
	elseif state.phase == "cockpit_view" then
		holdTarget = nil
		pcall(function()
			localPlayer.cameraMode = "Normal"
			localPlayer:resetCameraMode()
		end)
		log(string.format("id %d: chase view restored%s", id, uiNote()))
		state.shot = "chase"
		nextId()
	end
end

local function safeStep()
	local ok, err = pcall(step)
	pcall(logShotState, TEST_IDS[state.index])
	if not ok then
		log("error: " .. tostring(err))
		removeUserUpdateFunction("dsfforza_clonetest")
	end
end

log("clone test loaded; ids: " .. table.concat(TEST_IDS, ", "))
addUserUpdateFunction("dsfforza_clonetest", safeStep, TICK)
local viewSpeeds = false
for _, view in ipairs(VIEWS) do
	if string.find(view, "mph%d") then viewSpeeds = true end
end
if #HOLD_MPH > 0 or viewSpeeds then
	addUserUpdateFunction("dsfforza_speedhold", function() pcall(holdSpeed) end, 1)
end
if viewSpeeds then
	addUserUpdateFunction("dsfforza_follow", function() pcall(followCamera) end, 1)
end
