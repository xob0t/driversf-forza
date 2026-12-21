# In-game tests

Updated: 2026-12-13

In-game tests run through `tools\wsb\run-series.ps1` and `tools\wsb\guest\run-test.ps1`
either in headless VMware Workstation VMs (`-Vm`, preferred) or on the host (`-OnHost`,
takes over the screen). All runs use the vanilla game folder read-only, DriverNGHook 0.7.2,
the Lua probe in `tools/game/lua/`, and a copy of the player's save. Run folders land under
`%LOCALAPPDATA%\Temp\dsfforza-wsb\runs\`. (Windows Sandbox mode was removed after Windows
build 26300.9711 began bugchecking 0x3B on its first DirectX call.)

## Host runs (`run-series.ps1 -OnHost`)

Uses the same probe and `run-test.ps1 -OnHost`, with host-specific safeguards:

- Run folder: `<game drive>\dsfforza-run` (`-HostRunPath`, kept fixed so Windows Firewall's
  one-time prompt does not repeat), using hard links on the game volume.
- Profile and audio: backs up the Driver profile in Documents to `dsfforza-wsb\host-session`,
  switches to a 1280x720 window, mutes default speakers, and restores both (verified by hash)
  when done, paused (`out\wsb-pause`), or killed (`tools\wsb\host-session.ps1 Restore`).
- Window focus and placement: keys are sent only when `Driver.exe` is foreground
  (`keysSkipped` otherwise); calls Shell `MinimizeAll` to clear elevated windows; places the
  game on a secondary monitor when present, or primary top-left when single-monitor.

## VM runs (`run-series.ps1 -Vm`)

VMware Workstation runs `run-test.ps1` headless on WHP (`Monitor Mode: ULM`, SVGA 3D via
`ISBRenderer (VKRenderer)` on the host GPU), leaving the host desktop untouched.

- **Guest setup:** VM 1 `C:\VMs\dsfforza-test\dsfforza-test.vmx` and linked clone VM 2
  `C:\VMs\dsfforza-test2\dsfforza-test2.vmx`: 4 vCPU, 4 GB RAM, 80 GB growable SATA disk,
  BIOS (no vTPM/Secure Boot), SVGA 3D with 1 GB graphics memory (512 MB until 2026-11-14),
  no network/USB, muted HD audio, Windows 11 Pro 25H2 (MicroWin, local admin `dsf` /
  `dsfforza`, autologon, UAC off, Defender exclusions for `C:\Game`, `C:\Run`, `C:\Repo`,
  `C:\Output`, silent firewall rule for `C:\Run\Driver.exe`, 1600x900 desktop, 1280x720 game).
- **Build & control:** `tools\wsb\vm-build.ps1` (`Iso`, `Create`, `Install`, `Provision`,
  `Snapshot`, `Clone`); `tools\wsb\vm.ps1 Start|Status|Exec|Share|Stop|Revert|StopIdle
  [-Vm 1|2|all]`. `Revert` returns to snapshot `clean`. `tools\wsb\guest\fps.ps1` records
  30 s of presents via Intel PresentMon.
- **Shared folders:** `C:\Repo` (active checkout/worktree, read-only, repointed per series
  by `vm.ps1 Share`), `C:\Output` (`%LOCALAPPDATA%\Temp\dsfforza-wsb`, read-write),
  `C:\Profile` (Driver profile, read-only). `C:\Game` is a local retail-only copy ("Guest
  game folder" below; refreshed with `setup-vm.ps1 -Phase Game`).
- **Runs:** `run-series.ps1 -Vm` acquires a free VM, starts it with `vmrun -T ws start ...
  nogui`, copies the profile as 1280x720, and invokes `run-test.ps1` via
  `vmrun runProgramInGuest -interactive` into `C:\Output\runs\vm<id>-<stamp>`.
  `-CopyRepoFiles` copies archives/overrides into `C:\Run`.
- **Limitations/gotchas:** `vmware-vmx` runs elevated under `vmware-authd`, so normal
  processes cannot raise/lower its priority (`priority.ungrabbed = "low"` starves under host
  builds, so normal priority is kept). Right after logon, `runProgramInGuest -interactive`
  retries for up to 3 min while the desktop initializes. Files copied from read-only
  `C:\Repo` keep the ReadOnly attribute (`run-test.ps1` clears it). Headless install
  debugging uses `-VncPort 5971` + `uv run dsff vncshot 127.0.0.1 5971 shot.png`.

### VM pool

Two VMs run in parallel: VM 1 and its linked clone VM 2 (linked to VM 1's snapshot `clean`,
which must stay).

- **Pool & mutexes:** `$env:DSF_VMS` (or both default VMs in `vm-common.ps1`). Per-VM mutex
  `Local\dsfforza-vm-run-<id>` (VM 1 also takes legacy `Local\dsfforza-vm-run`); lifecycle
  mutexes `Local\dsfforza-vm-lifecycle[-<id>]`. Prefers an already-running free VM; `-VmId`
  pins one.
- **Queue (#60):** waiters write tickets under `dsfforza-wsb\vm\queue\` (locked by
  `Local\dsfforza-vm-queue`); each VM goes to the oldest live ticket whose pool includes it
  (avoiding PowerShell STA `WaitHandle.WaitAny` queue starvation). `Stop`, `Revert` and
  `Clone` queue the same way.
- **Settings (`$VmSettings` in `vm-common.ps1`):** 4 GB RAM, 1 GB graphics memory, 4 vCPU.
  `vm.ps1 Start` updates `.vmx` when powered off and restarts a running VM whose `vmware.log`
  shows older settings (`OLD SETTINGS` in `vm.ps1 Status`).
- **Idle power-off:** after each series, `vm.ps1 StopIdle` powers off a VM idle for
  `$env:DSF_VM_IDLE_MINUTES` (default 15; cold start takes ~75 s).
- **Game files in VM runs (#59):** each `-Vm` run copies the host's current
  `dsf_enhanced.asi` and `.ini` into `host-game\` (`run-test.ps1 -GameRootFrom`; `-Override`
  still wins) and records hashes in `result.json` (`dsfEnhanced`, `gameRoot`), warning if
  `C:\Game` root files drift from the host.
- **Memory sampler:** `run-test.ps1 -MemorySeconds 5` writes `memory.csv` (guest available
  and committed memory, hard page faults/s, GPU memory, `Driver.exe` private/WS/virtual) and
  records peaks in `result.json` `memory`.

**Memory measured** (full roster with `dsfcars.asi`, 6 probe IDs):

| setting (guest / graphics) | guest peak used | Driver.exe peak private / WS / virtual | vmware-vmx WS after boot | peak in game | run |
| --- | --- | --- | --- | --- | --- |
| 8 GB / 2 GB (old) | 2.92 GB of 8 | 982 / 685 / 1219 MB | 9.6 GB | 13.2 GB | 171 s |
| 4.5 GB / 1 GB | 2.86 GB, 1.75 GB avail | 988 / 691 / 1219 MB | 6.0 GB | 8.05 GB | 160–170 s |
| 4 GB / 1 GB (current) | 2.92 GB, 1.18 GB avail | 981 / 687 / 1219 MB | ~5.5 GB | 7.0–7.2 GB | 162 s |
| 4 GB / 512 MB (old) | 2.92 GB, 1.17 GB avail | 989 / 691 / 1229 MB | 5.5 GB | 7.03 GB | 160 s |

In ULM mode on WHP, `vmware-vmx` commits the entire guest RAM within ~80 s of power-on (no
page sharing or trimming), plus ~1.4 GB overhead plus the 3D allocation; `mksSandbox.exe`
adds ~0.5 GB per VM. Vanilla 1.04 `Driver.exe` is not LAA (2 GB cap), while the PC/VM copy
has the 4 GB LAA flag (`exe-vehicles.md`); the game peaks near 1.0–1.9 GB private. Two VMs
at 4 GB / 512 MB–1 GB run side by side at ~14.2 GB `vmware-vmx` + 0.7–0.9 GB `mksSandbox`,
with no guest paging stalls (median 8–22 hard page faults/s; ~38–45 fps via PresentMon).

### Slow VM sessions

Issues #77, #78: a VM session can boot into half-speed mode where every cockpit renders as a
flat grey shell (`IsInteriorLoaded` stays false because `TrafficSpooler.Busy()` never clears)
and probe cars past the first fail with `"NOT spooled after 40 ticks"`.

- **Cause:** during boot on a busy host, WHP vCPU TSC sync fails its 1 ms threshold 3 times;
  `vmware.log` logs `Syncing WHP TSCs failed after 3 attempts. Falling back to always
  trapping RDTSCs.` Every guest RDTSC then exits to the host for the entire session (2x
  slower CPU loops, 3x slower sequential/random disk I/O, Story load 52–59 s vs 27–51 s).
- **Fix:** `vm.ps1 Start` checks `vmware.log` once the desktop is up and reboots the VM
  (up to 3 power-ons) if that line appears; `vm.ps1 Status` flags it, and the probe logs
  `spooler busy` on `"NOT spooled"`.

### Loads on a busy host (#70)

Most `"Story world not ready"` failures were slow loads cut off at 150 s by competing host
CPU, not hangs (34 of 37 failed runs were still climbing in `Driver.exe` private bytes from
250 MB toward 650+ MB; only 3 sat flat as real hangs). Fixes:

- **Stall-based timeout (`run-test.ps1`):** fails only when `Driver.exe` private bytes make
  no new +4 MB high for `-StallSeconds` (120 s) or hit `-StorySeconds` (900 s), recording
  `storyStalled`, `storySeconds`, `storyPrivateMB`.
- **CPU gate (`run-series.ps1`):** holds the job pool for the VM's 4 vCPUs (all CPUs for
  `-OnHost`) and waits up to `-CpuGateSeconds` (600 s) until three 5 s samples show
  competing CPU (processes above BelowNormal + elevated) under `-CpuGate` (70%), logged to
  `cpu-gate.txt`.
- **RAM gate (`run-series.ps1 -Vm`, #613):** holds 7.7 GB (`VM_RAM`) in the job pool for
  the whole series and waits up to `-RamGateSeconds` (2700 s) for running builds to leave
  room (`batch.md`, "Job pool").
- **Auto-retry:** a run that fails before the world loads (stalled, capped, crash dialog,
  frontend exit) is retried once immediately on the same VM.

### Guest game folder

Issue #589: mirroring the full host game folder into `C:\Game` pulled in the owner's DXVK
`d3d9.dll`, DLSS 5 helper, world-LOD map (`795 MB`), and installed `dsfcars\`, causing three
failures:

- **Immediate exit (`0xC0000409`):** DXVK `d3d9.dll` loads from the game folder before
  System32 and fails because the VMs have no Vulkan.
- **Paused world & framed window:** with any `d3d9.dll` proxy in the run folder, 14 of 47
  runs stalled on the `PAUSED` menu after zoom (0 of 104 without one) and 39 of 47 lost
  borderless 1600x900 to framed 1280x720 (caused by a D3D9 device Reset; see below).
- **Black frames during traffic drives:** world map + unrewritten `LODEngineThresholdScale=0.25`
  + 4x MSAA pushed guest GPU memory past the old 512 MB cap.

**Fix (`tools\wsb\guest\guest-game.ps1`):** `setup-vm.ps1 -Phase Game` and `run-test.ps1`
include only the retail game folders (`bin`, `Common`, `Input`, `Install`, `Locale`, `media`,
plus `plugins` built per run) and exclude graphics API proxies (`d3d9.dll`, `dxgi.dll`,
`d3d11.dll`, ...), backups (`*.bak*`), logs and dumps. `Get-RunEnhancedIni` disables
`[DLSS5] Export/Helper` and `[DLAA] Enable` in guest runs. `run-test.ps1` also taps Esc (up
to 4 times) if no probe line arrives within `-PauseQuietSeconds` (20 s) after `go.lua`, and
warns if peak GPU memory reaches the VM's graphics memory cap.

### Full roster in a VM

Issue #610: because `C:\Game` omits `dsfcars\`, full-roster VM runs use an `-Overlay` plus
`-Asi` over the vanilla archive (`[archive] packages=1`):

- `tools\wsb\roster-overlay.ps1 -Build <build>` installs into a scratch folder and extracts
  `dsfcars\` + `Common\UserLuaScripts\` to `out\roster\overlay` and `plugins\dsfcars.asi`/`.ini`
  to `out\roster\plugin` (721 packages = 4.3 GB).
- `run-series.ps1 -Vm -Archives out\vanilla\Install\dngvehicles.sp -Asi ... -Overlay ...
  -Traffic -DriveSeconds 200` copies the overlay into the run (~100 s idle), cleans up the
  copy afterward, and records VM session settings from `vmware.log` into `vm.json`.

Measured on VM 1 (4 GB / 512 MB, plain settings, ID 170, 200 s traffic drive): 721 packages
with 35 slots peaked at 355 MB GPU / 1121 MB private; with 60 slots & live pools (78 Forza
models in traffic) 363 MB GPU / 1197 MB private — 204/204 drawn cockpit samples, 0 black
shots. Earlier black-frame full-roster runs were caused by the #589 `d3d9.dll` proxy +
unrewritten ini, not the roster.

### Guest GPU memory

Issue #610: guest GPU memory equals VMware's `svga.graphicsMemoryKB`. Using `tools\wsb\d3dlog\`
(detours `d3d9.dll` `TestCooperativeLevel`, `Reset`, `Present` and resource creators at their
first 5 bytes; the game device uses its own vtable), confirmed-runtime on the heavy case
(721 packages + world-LOD map + `LODEngineThresholdScale=0.25`):

- **At 512 MB:** GPU memory hit 510 MB during load; `Present` returned `D3DERR_DEVICELOST`
  (`0x88760868`), `TestCooperativeLevel` returned `D3DERR_DEVICENOTRESET`, and `Reset`
  recreated a framed 1280x720 window (no resource creator failed), dropping the game onto
  the `PAUSED` menu (confirming the mechanism behind #589's framed window/pause; runs with
  the old `d3d9.dll` proxy stayed black).
- **At 1 GB (current `$VmSettings`):** same heavy case peaked at 587–597 MB GPU / 1941 MB
  `Driver.exe` private across both VMs with zero device losses (`D3D_OK` throughout),
  borderless 1600x922, no pause, and 204/204 drawn samples; standard 721-car roster runs
  peaked at 346–353 MB GPU / 1116–1118 MB private.

#### Host cost

| setting | vmware-vmx WS in game | mksSandbox | vmware.log `VMMEM: Initial Reservation` |
| --- | --- | --- | --- |
| 4 GB / 512 MB | 7.0 to 7.2 GB | 0.45 to 0.55 GB | 7341 MB |
| 4 GB / 1 GB | 7.0 to 7.2 GB | 0.5 GB | 7853 MB |

Raising graphics memory from 512 MB to 1 GB adds ~0.5 GB reservation per VM and negligible
measured working set. Two VMs in game take 14.2 GB `vmware-vmx` + 0.7 GB `mksSandbox` (7.7 GB
per VM -> `jobpool.VM_RAM`). On this 31.9 GB host (24–27 GB available idle with owner apps),
~10–12 GB stays free with both VMs up, which is why the job pool enforces `SPARE = 3 GiB`
and VM RAM holds (#613).

## World-load and runtime crashes (diagnosed and fixed)

### Engine deferred UID list (`0x00BAE85A` / `0x00BAE8BE` / `0x00BAEBB2`)

- **Symptom:** fatal-error dialog 20–100 s after launch in ~50% of VM runs, including on the
  vanilla archive with no `dsfcars.asi` and no ported cars.
- **Cause (confirmed-static & runtime):** `FUN_00BAE790` (called every frame from
  `FUN_00699250`) walks the resource manager's pending UID slot list (`+0x127AC8`, list
  `0x0185A6B8`, count `+0x157AC8`) and faults on freed pointers. Triggered by
  `dsf_enhanced.asi`'s `[Startup] SkipLegalScreen`, which NOPed the legal screen's 5 s wait
  (`0x00799C4A`) so the loading-screen start (`FUN_004A20C0` at `0x00799C92`) zeroed the
  pending count (`mov dword [0x0188A6B8], 0` at `0x004A2153`) while 17–281 startup references
  were still pending.
- **Fix:** `dsf_enhanced` (`e9c3ba0`) preserves the pending list on the legal-screen call
  (0/26 crashes across vanilla and full-roster runs; VM runs copy the host's `dsf_enhanced.asi`).

### Lua crashes loading big user files

Faults at `0x005F078A` / `0x005F078D` / `0x005EE811` (`luaV_execute` reading a bad upvalue
pointer inside `ScriptLoader.ri_dofilefromdisk` -> `luaL_loadfile` + `lua_call`, `FUN_0065A7D0`
-> `FUN_00607800`) when loading full-roster generated Lua files (`ported.lua` 117 KB /
`hud.lua` 108 KB, ~2,600 / 1,900 constants in one chunk; 9 crashes before fix, never seen on
40-car files).

- **Fix (#44):** both bootstraps (`tools/game/lua/bootstrap.lua` and
  `tools/game/lua/player/bootstrap.lua`) wrap `user_open` via `rawset` (it is read-only in
  DriverNGHook's `_G` metatable) with `collectgarbage("stop")` / `collectgarbage("restart")`.
  0 faults in 15+ full-roster runs after the fix.

### Lua heap exhaustion after minutes of play (#56)

- **Symptom:** Lua VM faults (`0x005F01DD` NULL C-closure call, `0x005F078A` NULL upvalue,
  `0x005F7787`) and `register.lua: bad argument #1 to 'concat'` after minutes of full-roster
  garage browsing.
- **Cause (confirmed-runtime):** the game's Lua state allocates from one fixed 10 MB block
  (`asi.md`, "Lua heap"). Vanilla peaks at ~6 MB; full roster loads ~5 MB and hits ~8.5 MB
  (full with allocator overhead) in play. Lua raises `"not enough memory"`, the game's pcall
  wrapper (`FUN_005E4760`) swallows it, leaving closures half-updated and later freed.
- **Fix:** `dsfcars.asi` `[lua]` expands the block to 32 MB and falls back to a private
  overflow heap if ever exhausted. Verified over 108- and 268-step full-roster garage browses
  (peak 9 MB, 0 refused allocations, 0 faults).

### Menu round trips (#574) & missing plugin check (#224)

- **Menu round trips (`-MenuRounds N`):** re-runs `-MenuKeys` on each new `-MenuTrigger`
  across Story reloads (`Reload` waits for the world-sector list to empty, retries
  `-QuitKeys` through Pause -> MAP -> Down x 5 -> Up -> Enter; `-TapMs 250` prevents dropped
  taps on busy hosts).
- **Full-roster archive without `dsfcars.asi` (#224):** an archive past vanilla limits (1100
  entries / 2 GiB) crashes at `0x008FC12C` (`C0000005` write in async open `0x008FC0A0`,
  callers `005A1240 00868F4B 0079B8E9 0085D969`) before Lua runs. `run-series.ps1` now
  refuses such archives unless `-Asi` (or explicit `-NoAsi`) is passed.

## Core runtime findings and harness features

### Cloned vehicle and dual-loading (confirmed-runtime)

- A rebuilt `dngvehicles.sp` with a cloned vehicle at ID 304 (outside vanilla 62..303)
  spools via `TrafficSpooler.RequestMissionVehicle`, spawns via
  `GameVehicleResource.create{Model_Id = 304}`, and is drivable with patched
  `VSVH`/`VO3D`/`SPID`/`UPVH` IDs and SSLP/VSCT records.
- **Clone and source loaded together:** probing `266,304` spawns and drives 304 while 266
  remains resident with no crash.
- **Interior and exterior entries:** `N+1000` is the interior, `N+2000` is the clean
  exterior (`vehicle-model.md`); `VehicleLodSpooler.IsInteriorLoaded` / `IsExteriorLoaded`
  report both loaded for a driven car (`spoolsystem.IsEntityLoaded` returns true for any
  name and cannot be trusted).
- **Lua API dump:** `research/lua-api.tsv` (1,447 functions, 248 properties across 99
  libraries) collected at runtime via `Documentation.collectLuaDocumentation()`.

### The HUD needs a vehicleStats entry

Without a `vehicleStats[modelId]` entry, the HUD renders a stack of unrelated cars' badges
and plates over the scene (confirmed-runtime). Copying a vanilla entry or registering the
car's own `vehicleStats` table fixes it.

**Harness auto-loading (#184):** `run-test.ps1` automatically stages a build's sibling files
whenever an archive is named `dngvehicles.sp` (`dngvehicles.lua` -> `dsfcars\ported.lua`,
plus `gui\gui.sp`, `Fonts.fchunk`, `hud.lua`, and `Locale\<lang>\global.fchunk` when present;
`-ArchiveOnly` disables, `-Override`/`-LuaFiles` win; `register.interesting = false` stays
off unless `-LuaFiles` overrides it). If a probe or `-AheadIds` car still has no
`vehicleStats` entry, `clonetest.lua` gives it a copy of `[266]` with blank badge/plate
(`Manufacturer = 32`, `Model = 32`), eliminating stray HUD glyphs.

### Shots without the game's UI, captions, and `-Overlay`

- **No UI by default:** `clonetest.lua` (`hide_ui`, disabled by `-Ui` or `-MenuKeys`) holds
  `Menu.HideUI = 1` (write-only) and `Menu.ShowHUD = 0` every frame from the first spawn
  onward so rear plates, bumpers and cockpit corners stay unobstructed; car dials remain.
- **Caption strip:** every observe screenshot gets a 22 px black strip below the frame
  (`result.json` `shotCaptionPx`; skipped by `lights_diff`) naming shot, car (`model_id`,
  media, host), view, and `-Labels` archive label, synchronized from `[dsfforza] shot` lines
  in `Driver.log` before and after capture.
- **`-Overlay <folder>`:** lays another mod's unpacked tree (or a package install's
  `dsfcars\` + `Common\UserLuaScripts\`) over `C:\Run` (splitting junctions so `C:\Game` is
  never modified; chaining a foreign `bootstrap.lua` as `dsfcars\chained-bootstrap.lua`, and
  keeping an overlay's `DriverNGHook.asi`).

### Game behaviour the harness handles

- **Shift overview & `wait_go` (#305):** the save loads at zap level 7 (`localPlayer.position`
  is `(0,0,0)`). The harness sends 5 Up presses (scan code `0x48`), then writes
  `dsfcars\go.lua`; `clonetest.lua` waits for `zapcontroller.getZapLevel() <= 1` and
  `go.lua` before spawning car 1 so its chase/`-Views` shots are never missed.
- **Placement & paint (#227, #311):** `GameVehicleResource.create{SnapToTerrain = true, Position =
  zapcontroller.ZapCameraGetTargetPos(), ShaderParams = { [0] = N }}` spawns the first car with
  deterministic palette entry `N` (`-Palette`), then `SetZapLevel(1, ...)` +
  `ZapIntoVehicle(..., {disableZapFlash = true})` possess it. Cars after the first also spawn
  via `GameVehicleResource.create` at deterministic `Atlas` road slots (25 m steps anchored to
  car 1's road in a fixed middle/inner lane, re-anchoring 25 m ahead of the current car after
  driving or teleports): confirmed-static in `Driver.exe`, `Spawn.Spawn{type =
  "InFrontOfVehicle"}` (`0x6717f0`) ignores `position`/`heading` and breaks ties between clear
  lanes via RNG (`0x7f8a50` -> `0x8662a0`).
- **Traffic clearing:** by default `clonetest.lua` disables traffic, parked cars and
  interesting vehicles (`civilianTraffic.setTrafficOnOff(false)`, `ParkedVehicles.SetEnabled(false)`,
  `InterestingVehicleManager.Enable(false)`) and clears 150 m around each probe car
  (`ClearAreaOfVehicles`) so traffic cannot ram probe cars between shots. `-Traffic` (or
  `-TrafficIds`) keeps traffic enabled.
- **No Lua file writes:** `io` resolves through `COM:` and refuses writes; probes log via
  `print` to `Driver.log`.

## Traffic

- `TrafficSpooler.RequestTrafficVehicles` (`0x0066E560` -> `0x005A79F0`) takes `(count,
  {ids})`, replacing the traffic spool list without changing road spawn weights (detailed in
  `traffic.md`).
- Ambient traffic comes from `media/san_franciscoAI.fchunk`; interesting vehicles come from
  the 17 regions passed to `InterestingVehicleManager.SetInterestingVehicleRegions`, which
  `register.lua` extends (`traffic.md`, `game-lua.md`).
- **Never put a probe ID in `-TrafficIds`:** `FUN_005A7490` hits an `INT3` breakpoint at
  `0x005A759B` (exit `0x80000003`, offset `0x001A759B`) if a requested traffic model is
  already spooled as a mission vehicle (`FUN_0059CFC0` / `FUN_0059CD20`) unless it matches
  spooler `+0xDB4`.

## Converter milestones verified in game (confirmed-runtime)

Key engine/format behaviours proved by early in-game converter runs (Oct 2026):

- **Geometry, normals, axes, UIDs:** player cars render from `N+2000` (clean exterior) and
  `N+1000` (interior), while `N` (full) provides traffic/damage/physics. Normals (VDCL
  semantic 5) are spherical angles (polar/azimuth). Forza front is `-z` vs DSF `+z`
  (`Placement` rotates 180° about y). Resource UIDs require byte 7 `< 0x80` (the engine
  uses bit 7 as a resolved-pointer flag; vanilla shape byte 1 = `0x12`, byte 7 = `0x2D`).
- **Part UIDs are global keys:** sharing host `MODL` part UIDs caused a driven ported car to
  turn into its host when the host re-spooled (`VehicleLodSpooler.RequestVehicle`); renewing
  part UIDs in `clone_vehicle.renew_uids` and enforcing uniqueness in `upvh lint` fixed it.
- **Sky-light, ride height, seats, glass UVs:** position component 4 is baked sky-light AO
  (0 rendered cockpits/paint black); Forza `y = 0` is body bottom (`StockRideHeight` above
  ground); driver seat marker (UPVH role 10) must follow the cockpit eye; interior glass UV0
  must sit in the clean flat block (`u 0.065..0.115, v 0.13..0.245`) and exterior glass in
  `u 0.14..0.98, v 0.004..0.12` to avoid cracks/streaks on undamaged glass.
- **Gauges & head camera:** calibrated needle tables + VO3D `p605` track forced speeds
  (`-HoldMph '30,60,90'`) clockwise within ~1 minor tick; `damage.interior_uv1` previously
  overwrote needle gauge IDs (fixed). `cockpit.camera_params` places the head camera at
  Forza's `CarPartPositions[PartId=9] + CamCockpitOffset` with a level `p433..435` look-at
  target (`cockpit.md`).
- **HUD names & badges:** HUD reads numeric `Manufacturer`/`Model` glyph codes (not string
  names); `gui_assets` + `dsfcars.asi [hud]` supply 16-bit badges/plates and `global.fchunk`
  string IDs (`gui-assets.md`).
- **Damage panels & wheels:** `--damage` crumples/detaches Forza panels and cracks glass;
  wheel orientation/rear-axle size/wheelbase sign fixes aligned wheels cleanly; host-172
  invisible body bug on the Cuda was isolated as host-172-specific.

## Dyno and off-road test harness

`run-series.ps1 -Dyno` (`tools/game/lua/dsfcars/dyno.lua`, `src/dsfforza/harness/dyno.py`)
measures handling in game (results in `handling.md`):

- **Track:** straight level stretch of `marin_4l_centre_01` at `(1671.4, 30.6, -4452.0)`,
  heading `-1.0257` (~2 km), traffic/parked/IVs disabled and cleared.
- **Sampling:** Lua updates run at 125 Hz (`0.008 s`); physics steps are `0.04 s`
  (`0x00DDB90C`). Logs `dy <id> <run> <n> <speed> <x> <y> <z> <lateral> <yaw> <couple>`.
- **Lane keeper:** cars drift left without steering; forcing `matrix` or `speed` stalls
  physics. Closed-loop sideways couples via `GameVehicleResource.applyImpulseAtPoint` at
  `+-1.5 m` (SI impulses matching VO3D `p16` yaw inertia) keep cars within 1–3 m over 1.3 km.
  `-DynoKeep 'impulse:1:24'` releases at 24 m/s so scripted steering/handbrake inputs act on
  a free car.
- **Run alignment & schedules:** runs start only on forward motion from standstill (avoiding
  trailing brake keys reversing into the next car); `@mph` steps time from standstill to
  target speed; lifted handbrake flicks (`Space+Right` then `None`) repeat within 0–8° vs
  6–21° throttle-on. Repeatability: 0–60/0–100 within `0.05 s`, top speed `0.2 mph`,
  braking `0.3 m`. Session cap: ~10 `RequestMissionVehicle` cars per run.
- **Off-road test:** dirt start of `sutro_shortcut_15` (`-DynoStart
  '-3908.5,36,3396.4,-1.4798'`, ~35 m dirt, `dyno --dirt` measures 0–10/0–20 mph, 0.5 s peak
  braking g and dirt yaw rate using Lua tick game time, unaffected by VM wall-clock slowdown).
  Ocean Beach sand (`x < -4480`) is unsimulated; dirt shares the same soft-surface flag
  (`+0x10`, `handling.md`). `gameVehicle.isOffRoad` counts wheels off the road network, not
  surface type. `-DynoScan` drops the car at test points with screenshots.

## Open

1. A damaged ported car while its host is simultaneously loaded (re-spooling the host
   without damage passed; damaged-while-host-loaded remains untested).
2. M5 cockpit white button blocks / dark dial lighting (seen Oct 2026; not rechecked after
   subsequent cockpit/digital-dash changes, #171).
3. Raising per-vehicle MDXN/NONR size limits (`spool-limits.md`): not needed so far
   (572/573 keep full-entry Forza LODs 3/4/5; only `KOE_CCXR_09` drops to 4/5/5).
