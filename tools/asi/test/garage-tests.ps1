<#
.SYNOPSIS
In-game tests of dsfcars.asi's garage module, in a headless VM by default (-Vm).
The VM copies the host's profile into the guest at the start of every series, so
set, vanilla and check don't share each other's save there; garage, biggroup and
roundtrip work. Pass -OnHost (or -Vm:$false) to run outside the VM.

.DESCRIPTION
  set     vanilla archive, plugin: set unlocked/owned/driven/take-a-ride for IDs
      305, 320, 500, 650, 999, TriggerAutoSave (writes dsfcars-garage.dat)
  vanilla   same save, NO plugin: the game loads it and reaches Story; flags of
      the added IDs read false
  check   plugin again: the flags are back from dsfcars-garage.dat
  garage  a port_batch build folder (-Build) plus 600 fake vehicleStats entries
      360..959 in 60 makers; opens garage 1 and walks the maker list with menu
      keys (screenshots menu-NN.png)
  biggroup  vanilla archive, 39 vanilla cars in one maker group (cfg_biggroup.lua): scrolls
      the card window to the end and back, picks car 24 and leaves the garage
      (Driver.log "[dsfforza.garage] player drives model 192"); not in the default set
  roundtrip  vanilla archive, 41 vanilla cars in the first maker group and 20 fake one-car makers
      past the 40 the menu script declares (cfg_biggroup_makers.lua):
      three worlds, each scrolling the card window to the end, then leaving the garage and
      quitting to the main menu (run-test.ps1 -MenuRounds, Reload, -QuitKeys; issue #574);
      dsfcars.log has the key wraps of each world's menu; not in the default set
Each run's folder is printed; src\dsfforza\game\savecheck.py reads its save\ copy.

.EXAMPLE
.\tools\asi\test\garage-tests.ps1 -Build out\build     # all four (in VM)
.\tools\asi\test\garage-tests.ps1 -Only garage -Build out\build
.\tools\asi\test\garage-tests.ps1 -Only biggroup
#>
param(
    [string[]]$Only = @('set', 'vanilla', 'check', 'garage'),
    [string]$Build,
    [switch]$Vm = $true,
    [switch]$OnHost
)

$ErrorActionPreference = 'Stop'
if ($Only -contains 'garage' -and -not $Build) {
    throw 'The garage test requires -Build <path to a port_batch build folder>.'
}
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path
$series = Join-Path $repo 'tools\wsb\run-series.ps1'
$lua = 'tools\asi\test\lua'
$boot = "bootstrap.lua=$lua\bootstrap.lua;dsfcars\savetest.lua=$lua\savetest.lua"
$mode = @{}
if ($OnHost) { $mode.OnHost = $true }
elseif ($Vm) { $mode.Vm = $true }

# run-series.ps1 queues on a named mutex and starts or replaces the sandbox itself.
$vanilla = 'out\vanilla\Install\dngvehicles.sp'
if ($Only -contains 'set') {
    & $series @mode -Archives $vanilla -ProbeIds 266 -WaitSeconds 240 -ShotSeconds 15 -Asi out\asi\dsfcars.asi `
        -LuaFiles "$boot;dsfcars\savetest_cfg.lua=$lua\cfg_set.lua"
}
if ($Only -contains 'vanilla') {
    & $series @mode -Archives $vanilla -ProbeIds 266 -WaitSeconds 240 -ShotSeconds 15 `
        -LuaFiles "$boot;dsfcars\savetest_cfg.lua=$lua\cfg_check.lua"
}
if ($Only -contains 'check') {
    & $series @mode -Archives $vanilla -ProbeIds 266 -WaitSeconds 240 -ShotSeconds 15 -Asi out\asi\dsfcars.asi `
        -LuaFiles "$boot;dsfcars\savetest_cfg.lua=$lua\cfg_check.lua"
}
if ($Only -contains 'biggroup') {
    # Vanilla archive, Ford and Dodge filed under Chevrolet (39 cars): open it, scroll
    # through the window to the end and back, pick car 24 and leave the garage.
    $keys = @('Enter:3') + @(1..9 | ForEach-Object { 'Down:1' }) + @('Enter:3') + @(1..40 | ForEach-Object { 'Right:0.8' }) +
        @(1..15 | ForEach-Object { 'Left:0.8' }) + @('Enter:5', 'Enter:8', 'Esc:5', 'Enter:15')
    & $series @mode -Archives $vanilla -ProbeIds 266 -ZoomPresses 0 -WaitSeconds 360 -ShotSeconds 15 -Asi out\asi\dsfcars.asi `
        -LuaFiles ("$boot;dsfcars\savetest_cfg.lua=$lua\cfg_biggroup.lua;dsfcars\garagetest_on.lua=$lua\garagetest_on.lua") `
        -MenuKeys ($keys -join ',')
}
if ($Only -contains 'roundtrip') {
    # Vanilla archive, 41 vanilla cars in the first maker group, 20 fake one-car makers after it (cfg_biggroup_makers.lua): three
    # visits, each scrolling the card window to the end, leaving the garage and quitting to the
    # main menu (issue #574: the window must keep moving in every world).
    $keys = @('Enter:5', 'Enter:5') + @(1..45 | ForEach-Object { 'Right:1' }) + @('Esc:4', 'Esc:4', 'Esc:4', 'Enter:5', 'Reload')
    $quit = @('Esc:5') + @(1..5 | ForEach-Object { 'Down:1.5' }) + @('Enter:4', 'Up:2', 'Enter:8')
    & $series @mode -Archives $vanilla -ProbeIds 266 -ZoomPresses 0 -WaitSeconds 900 -ShotSeconds 30 -Asi out\asi\dsfcars.asi `
        -LuaFiles ("$boot;dsfcars\savetest_cfg.lua=$lua\cfg_biggroup_makers.lua;dsfcars\garagetest_on.lua=$lua\garagetest_on.lua") `
        -MenuKeys ($keys -join ',') -MenuRounds 3 -TapMs 250 -QuitKeys ($quit -join ',')
}
if ($Only -contains 'garage') {
    $keys = @('Enter:3', 'Up:2', 'Up:1.5', 'Up:1.5', 'Enter:3', 'Right:1.5', 'Esc:2') + @(1..60 | ForEach-Object { 'Down:0.35' }) +
        @('Enter:3', 'Right:1.5', 'Esc:2', 'Esc:2')
    & $series @mode -Archives "$Build\dngvehicles.sp" -ProbeIds 305 -WaitSeconds 480 -ShotSeconds 15 -Asi out\asi\dsfcars.asi `
        -Override "Install\gui.sp=$Build\gui\gui.sp;media\Fonts.fchunk=$Build\gui\Fonts.fchunk" `
        -LuaFiles ("$boot;dsfcars\savetest_cfg.lua=$lua\cfg_garage.lua;dsfcars\garagetest_on.lua=$lua\garagetest_on.lua;" +
                   "dsfcars\ported.lua=$Build\dngvehicles.lua;dsfcars\hud.lua=$Build\gui\hud.lua") `
        -MenuKeys ($keys -join ',')
}
