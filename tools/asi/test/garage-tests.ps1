<#
.SYNOPSIS
In-game tests of dsfcars.asi's garage module, in a headless VM by default (-Vm).
In -Vm mode, set -> vanilla -> check chain the guest's savegames folder across
series via run-series.ps1 -SaveIn / -SaveOut (leaving the host profile untouched)
and run `dsff savecheck` after each step. Pass -OnHost to run on the host instead.

.DESCRIPTION
  set     vanilla archive, plugin: set unlocked/owned/driven/take-a-ride for IDs
      305, 320, 500, 650, 999, TriggerAutoSave (writes dsfcars-garage.dat)
  vanilla   same save, NO plugin: the game loads it, reaches Story, flags of
      the added IDs read false, and TriggerAutoSave writes an unmodded save
      without disturbing dsfcars-garage.dat
  check   same save, plugin again: the flags are back from dsfcars-garage.dat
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
.\tools\asi\test\garage-tests.ps1 -Only set,vanilla,check
.\tools\asi\test\garage-tests.ps1 -Build out\build     # all four (in VM)
.\tools\asi\test\garage-tests.ps1 -Only vanilla,check -SaveDir out\garage-save-...\set
.\tools\asi\test\garage-tests.ps1 -Only garage -Build out\build
.\tools\asi\test\garage-tests.ps1 -Only biggroup
#>
param(
    [string[]]$Only = @('set', 'vanilla', 'check', 'garage'),
    [string]$Build,
    [string]$SaveDir,
    [switch]$Vm,
    [switch]$OnHost
)

$ErrorActionPreference = 'Stop'
if ($Only -contains 'garage' -and -not $Build) {
    throw 'The garage test requires -Build <path to a port_batch build folder>.'
}
if ($OnHost -and $Vm) {
    throw '-OnHost and -Vm exclude each other.'
}
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path
$series = Join-Path $repo 'tools\wsb\run-series.ps1'
$lua = 'tools\asi\test\lua'
$boot = "bootstrap.lua=$lua\bootstrap.lua;dsfcars\savetest.lua=$lua\savetest.lua"
$mode = @{}
if ($OnHost) { $mode.OnHost = $true }
else { $mode.Vm = $true }

$needsAsi = @($Only | Where-Object { $_ -in 'set', 'check', 'biggroup', 'roundtrip', 'garage' }).Count -gt 0
$asiPath = Join-Path $repo 'out\asi\dsfcars.asi'
if ($needsAsi -and -not (Test-Path -LiteralPath $asiPath -PathType Leaf)) {
    throw "out\asi\dsfcars.asi not found; build it first with .\tools\asi\build.ps1"
}
if (-not $OnHost -and ($Only -contains 'vanilla' -or $Only -contains 'check') -and $Only -notcontains 'set' -and -not $SaveDir) {
    throw 'In -Vm mode, running vanilla or check without set requires -SaveDir <savegames folder with autosave.dat>.'
}

$testIds = @(305, 320, 500, 650, 999)
$testIdsCsv = $testIds -join ','

function Invoke-SaveCheck([string]$Folder) {
    $prevEap = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $out = & uv run --project $repo dsff savecheck $Folder --ids $testIdsCsv
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($code -ne 0) { throw "savecheck exited with $code for $Folder" }
    return @($out)
}

function Get-BlockHighIds([string[]]$Lines) {
    $map = @{}
    foreach ($line in $Lines) {
        if ($line -match '^\s+([a-z0-9 -]+):.*; IDs >= 304: (.+)$') {
            $map[$Matches[1].Trim()] = $Matches[2].Trim()
        }
    }
    return $map
}

$saveWorkDir = $null
$currentSave = $SaveDir
$baselineHighIds = $null
$seedExpectedCount = $null
if (-not $OnHost -and (@($Only | Where-Object { $_ -in 'set', 'vanilla', 'check' }).Count -gt 0)) {
    $saveWorkDir = Join-Path $repo "out\garage-save-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
    New-Item -ItemType Directory -Force -Path $saveWorkDir | Out-Null
    if (-not $currentSave -and $Only -contains 'set') {
        # Seed set from a clean copy of the host profile's autosave.dat without any existing
        # side file (dsfcars-garage.dat / dsfforza-garage.dat), leaving the host profile untouched.
        $hostSaves = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Ubisoft\Driver San Francisco\reloaded\savegames'
        $hostAutosave = Join-Path $hostSaves 'autosave.dat'
        if (-not (Test-Path -LiteralPath $hostAutosave -PathType Leaf)) {
            throw "Host savegames has no autosave.dat ($hostSaves); pass -SaveDir instead."
        }
        $seedDir = Join-Path $saveWorkDir 'seed'
        New-Item -ItemType Directory -Force -Path $seedDir | Out-Null
        Copy-Item -LiteralPath $hostAutosave -Destination (Join-Path $seedDir 'autosave.dat') -Force
        $hostCustom = Join-Path $hostSaves 'autosave_custom.dat'
        if (Test-Path -LiteralPath $hostCustom -PathType Leaf) {
            Copy-Item -LiteralPath $hostCustom -Destination (Join-Path $seedDir 'autosave_custom.dat') -Force
        }
        $currentSave = $seedDir
        $seedExpectedCount = $testIds.Count
        '--- garage-tests: seed (read-only copy of host autosave.dat, no side file) ---'
        $seedCheck = Invoke-SaveCheck $seedDir
        foreach ($line in $seedCheck) { "  [savecheck] $line" }
        $baselineHighIds = Get-BlockHighIds $seedCheck
    } elseif ($currentSave) {
        $seedCheck = Invoke-SaveCheck $currentSave
        $baselineHighIds = Get-BlockHighIds $seedCheck
    }
}

$stepCounts = @{}

function Invoke-SaveRoundTripStep {
    param(
        [Parameter(Mandatory)] [ValidateSet('set', 'vanilla', 'check')] [string]$Step,
        [Parameter(Mandatory)] [hashtable]$SeriesParams,
        [string]$SaveInDir,
        [string]$SaveOutDir
    )
    $callParams = @{ CopySave = $true }
    foreach ($k in $SeriesParams.Keys) { $callParams[$k] = $SeriesParams[$k] }
    if ($SaveInDir) { $callParams.SaveIn = $SaveInDir }
    if ($SaveOutDir) { $callParams.SaveOut = $SaveOutDir }

    "--- garage-tests: $Step ---"
    $runDir = $null
    & $series @callParams | ForEach-Object {
        $_
        if ($_ -match '^=== .+ -> (.+)$') { $runDir = $Matches[1].Trim() }
    }
    if (-not $runDir -or -not (Test-Path -LiteralPath (Join-Path $runDir 'result.json') -PathType Leaf)) {
        throw "garage-tests ${Step}: run did not produce result.json"
    }
    $result = Get-Content -LiteralPath (Join-Path $runDir 'result.json') -Raw | ConvertFrom-Json
    if ($result.stage -ne 'finished' -or $result.crashed -or $result.error) {
        throw "garage-tests ${Step}: run failed (stage=$($result.stage), crashed=$([bool]$result.crashed), error=$($result.error), run=$runDir)"
    }

    $driverLog = Join-Path $runDir 'Driver.log'
    if (-not (Test-Path -LiteralPath $driverLog -PathType Leaf)) {
        throw "garage-tests ${Step}: Driver.log missing in $runDir"
    }
    $saveTestLines = @(Select-String -LiteralPath $driverLog -Pattern '\[dsfforza\.savetest\]' | ForEach-Object { $_.Line.Trim() })
    foreach ($line in $saveTestLines) { "  $line" }

    $asiLog = Join-Path $runDir 'dsfcars.log'
    if ($Step -eq 'vanilla') {
        if (Test-Path -LiteralPath $asiLog -PathType Leaf) {
            throw "garage-tests vanilla: unexpected dsfcars.log in $runDir (must run without dsfcars.asi)"
        }
    } elseif (Test-Path -LiteralPath $asiLog -PathType Leaf) {
        $garageLines = @(Select-String -LiteralPath $asiLog -Pattern 'garage:' | ForEach-Object { $_.Line.Trim() })
        foreach ($line in $garageLines) { "  [dsfcars.log] $line" }
    }

    $saveText = $saveTestLines -join "`n"
    if ($saveText -notmatch 'profile checks done') {
        throw "garage-tests ${Step}: savetest did not complete (Driver.log in $runDir)"
    }
    $tarMatches = [regex]::Matches($saveText, 'take-a-ride count (\d+)')
    if ($tarMatches.Count -gt 0) {
        $stepCounts[$Step] = [int]$tarMatches[$tarMatches.Count - 1].Groups[1].Value
    }
    switch ($Step) {
        'set' {
            if ($saveText -notmatch 'asi: save true,') { throw "garage-tests set: dsfcars.asi save hooks not active ($runDir)" }
            if ($saveText -notmatch 'TriggerAutoSave:') { throw "garage-tests set: TriggerAutoSave not logged ($runDir)" }
            foreach ($id in $testIds) {
                if ($saveText -notmatch "set id ${id}: unlocked true owned true new true driven true") {
                    throw "garage-tests set: expected all flags true for ID $id ($runDir)"
                }
            }
        }
        'vanilla' {
            if ($saveText -notmatch 'asi: save false, garage false, groups none, max listed id none') {
                throw "garage-tests vanilla: expected unmodded game with no plugin ($runDir)"
            }
            if ($saveText -notmatch 'TriggerAutoSave:') { throw "garage-tests vanilla: TriggerAutoSave not logged ($runDir)" }
            foreach ($id in $testIds) {
                # Vanilla GetVehicleUnlocked/Owned/New search the 304-slot flag list and always
                # return false for IDs >= 304. Vanilla GetVehicleDriven (0x67C320) indexes
                # [profile+0x20B0] without a range check, so IDs >= 320 read neighboring block bits.
                if ($saveText -notmatch "check id ${id}: unlocked false owned false new false") {
                    throw "garage-tests vanilla: expected unlocked/owned/new false for ID $id ($runDir)"
                }
            }
        }
        'check' {
            if ($saveText -notmatch 'asi: save true,') { throw "garage-tests check: dsfcars.asi save hooks not active ($runDir)" }
            foreach ($id in $testIds) {
                if ($saveText -notmatch "check id ${id}: unlocked true owned true new true driven true") {
                    throw "garage-tests check: expected all flags true for ID $id from side file ($runDir)"
                }
            }
            if ($stepCounts.ContainsKey('vanilla') -and $stepCounts.ContainsKey('check')) {
                if ($stepCounts['check'] -ne $stepCounts['vanilla'] + $testIds.Count) {
                    throw "garage-tests check: take-a-ride count $($stepCounts['check']) != vanilla $($stepCounts['vanilla']) + $($testIds.Count) ($runDir)"
                }
            }
        }
    }

    $inspectSave = if ($SaveOutDir) { $SaveOutDir } else { Join-Path $runDir 'save' }
    if (-not (Test-Path -LiteralPath (Join-Path $inspectSave 'autosave.dat') -PathType Leaf)) {
        throw "garage-tests ${Step}: no autosave.dat exported at $inspectSave"
    }
    $checkOut = Invoke-SaveCheck $inspectSave
    foreach ($line in $checkOut) { "  [savecheck] $line" }
    $checkText = $checkOut -join "`n"
    if ($checkText -match 'PROBLEMS:' -or $checkText -notmatch '19704 bytes, version 1, OK') {
        throw "garage-tests ${Step}: autosave.dat check failed ($inspectSave)"
    }
    $highNow = Get-BlockHighIds $checkOut
    foreach ($field in 'flag list', 'unlocked-ever', 'array-3', 'take-a-ride') {
        if ($highNow[$field] -ne 'none') {
            throw "garage-tests ${Step}: vanilla autosave.dat $field has IDs >= 304: $($highNow[$field]) ($inspectSave)"
        }
    }
    if ($baselineHighIds) {
        foreach ($field in 'driven', 'owned list') {
            if ($highNow[$field] -ne $baselineHighIds[$field]) {
                throw "garage-tests ${Step}: vanilla autosave.dat $field changed IDs >= 304 from $($baselineHighIds[$field]) to $($highNow[$field]) ($inspectSave)"
            }
        }
    }
    if ($checkText -notmatch 'dsfcars-garage\.dat: (\d+) entries') {
        throw "garage-tests ${Step}: dsfcars-garage.dat missing or damaged ($inspectSave)"
    }
    $entryCount = [int]$Matches[1]
    if ($null -ne $seedExpectedCount -and $entryCount -ne $seedExpectedCount) {
        throw "garage-tests ${Step}: expected $seedExpectedCount entries in dsfcars-garage.dat, got $entryCount ($inspectSave)"
    } elseif ($entryCount -lt $testIds.Count) {
        throw "garage-tests ${Step}: expected at least $($testIds.Count) entries in dsfcars-garage.dat, got $entryCount ($inspectSave)"
    }
    foreach ($id in $testIds) {
        if ($checkText -notmatch "id ${id}: block flags -; side flags unlocked,owned,new, bits \['unlocked-ever', 'driven', 'take-a-ride'\], owned list True") {
            throw "garage-tests ${Step}: unexpected savecheck entry for ID $id ($inspectSave)"
        }
    }
    "  PASS: $Step ($runDir)"
}

# run-series.ps1 queues on a named mutex and starts or replaces the sandbox itself.
$vanilla = 'out\vanilla\Install\dngvehicles.sp'
if ($Only -contains 'set') {
    $setOut = if ($saveWorkDir) { Join-Path $saveWorkDir 'set' }
    Invoke-SaveRoundTripStep -Step set -SaveInDir $currentSave -SaveOutDir $setOut -SeriesParams (@{
        Archives = $vanilla; ProbeIds = '266'; WaitSeconds = 240; ShotSeconds = 15
        Asi = 'out\asi\dsfcars.asi'
        LuaFiles = "$boot;dsfcars\savetest_cfg.lua=$lua\cfg_set.lua"
    } + $mode)
    if ($setOut) { $currentSave = $setOut }
}
if ($Only -contains 'vanilla') {
    $vanillaOut = if ($saveWorkDir) { Join-Path $saveWorkDir 'vanilla' }
    Invoke-SaveRoundTripStep -Step vanilla -SaveInDir $currentSave -SaveOutDir $vanillaOut -SeriesParams (@{
        Archives = $vanilla; ProbeIds = '266'; WaitSeconds = 240; ShotSeconds = 15
        LuaFiles = "$boot;dsfcars\savetest_cfg.lua=$lua\cfg_vanilla.lua"
    } + $mode)
    if ($vanillaOut) { $currentSave = $vanillaOut }
}
if ($Only -contains 'check') {
    $checkOut = if ($saveWorkDir) { Join-Path $saveWorkDir 'check' }
    Invoke-SaveRoundTripStep -Step check -SaveInDir $currentSave -SaveOutDir $checkOut -SeriesParams (@{
        Archives = $vanilla; ProbeIds = '266'; WaitSeconds = 240; ShotSeconds = 15
        Asi = 'out\asi\dsfcars.asi'
        LuaFiles = "$boot;dsfcars\savetest_cfg.lua=$lua\cfg_check.lua"
    } + $mode)
    if ($checkOut) { $currentSave = $checkOut }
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
