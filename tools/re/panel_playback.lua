-- Substitute for dsfcars/lightstest.lua in the headless harness only.
-- Reuse its two real Up/Down drives below and above the speed switch. No
-- setLights calls. See research/panel-playback.md for the archive and shots.
local M = {}
local car, id, camera, last, ticks, target

function M.configure() end

local function log(s)
    print("[dsfforza.lights] id " .. id .. ": " .. s)
end

local function sync()
    local path = (rawget(_G, "UserLuaMediaPath") or "") .. "dsfcars\\lightsync.lua"
    local f = io.open(path, "r")
    if f == nil then return end
    local s = f:read("*a")
    f:close()
    return tonumber(s:match("-?%d+"))
end

-- Start of the dyno straight. Park the previous car behind the start.
local function place(vehicle, back)
    local m = setYRotation(-1.0257)
    m[3] = vec.vector(1671.4, 30.6, -4452, 1) - m[2] * back
    vehicle.matrix = m
    vehicle.velocity = vec.vector(0, 0, 0, 0)
end

-- As in clonetest.lookMatrix, follow a fixed rear three-quarter view.
local function follow()
    if not car then return end
    if not target then
        place(car, 0)
        return
    end
    car.speed = target
    local m = car.matrix
    local p = m[3] + m[0] * 1.7 + m[1] * 1.72 - m[2] * 4.15
    local z = p - (m[3] + m[1] * 0.97 - m[2] * 1.65)
    z = z * (1 / math.sqrt(z.x*z.x + z.y*z.y + z.z*z.z))
    local x = vec.vector(z.z, 0, -z.x, 0) * (1 / math.sqrt(z.x*z.x + z.z*z.z))
    local view = setYRotation(0)
    view[0] = x
    view[1] = vec.vector(z.y*x.z, z.z*x.x - z.x*x.z, -z.y*x.x, 0)
    view[2], view[3] = z, p
    camera.matrix = view
end

addUserUpdateFunction("dsff_panel_camera", follow, 1)

function M.start(spool, vehicle, previous)
    id, car, ticks, last, target = spool, vehicle, 0, nil, nil
    if previous then pcall(place, previous, 40) end
    camera = CameraSystem.CreateCamera()
    game_camera.viewport = nil
    camera.viewport = 0
    CameraSystem.EnableLuaDebugCameras(true)
end

function M.step()
    ticks = ticks + 1
    if ticks == 4 then
        target = 0
        log("ready 0 phases")
    end
    local phase = sync()
    if phase == 90 or phase == 91 then
        if last ~= phase then
            place(car, 0)
            target = phase == 90 and 20 or 30
            last = phase
            log("holding " .. target .. " m/s")
        elseif ticks % 2 == 0 then
            log(string.format("phase %d speed %.2f m/s", phase, car.speed))
        end
    elseif (phase == -1 and last) or ticks > 180 then
        log("finished at phase " .. tostring(last))
        car.speed = 0
        car = nil
        CameraSystem.EnableLuaDebugCameras(false)
        game_camera.viewport = 0
        camera:delete()
        return true
    end
end

return M
