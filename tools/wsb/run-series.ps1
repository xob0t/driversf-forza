<#
.SYNOPSIS
Runs tools/wsb/guest/run-test.ps1 once per archive in a headless test VM (the
default, or -Vm) or on the host (-OnHost), one after another, and prints each
run's outcome and probe lines.

.DESCRIPTION
-OnHost runs the game on this PC instead (when nobody is using it: the game window
takes the foreground). The run folder is built under -HostRunPath, on the game's
volume so files can be hard links. For the series, the Driver profile in Documents
is backed up and switched to a -Resolution window, and the default speakers are
muted (tools\wsb\host-session.ps1); both are restored afterwards, while out\wsb-pause
holds the runs, and, if the series is killed, by a watcher process once its game has
closed (failing that, by the next series of any kind).

-Vm (the default when -OnHost is not given) runs the game in a headless VMware test VM (tools\wsb\vm.ps1; built by
vm-build.ps1): nothing shows on the host desktop and the host profile and speakers
are left alone. The series takes a free VM of the pool (vm-common.ps1: $env:DSF_VMS,
else C:\VMs\dsfforza-test and dsfforza-test2 if they exist; a running one first), or
waits for the first to come free, behind the series that were waiting before it (first
come, first served; vm-common.ps1 Enter-VmPool); -VmId pins one (1, 2, or a name). Each
run takes the host game folder's current dsf_enhanced.asi and .ini (copied into the run
folder's host-game\), not the guest's C:\Game copies, unless -Override names them;
result.json "dsfEnhanced" has their hashes. Each VM has its own
mutexes (Local\dsfforza-vm-run-<id>; VM 1 also the old Local\dsfforza-vm-run), so VM
series don't wait for host series, nor for a series on another VM. The VM
is started (no window) if it isn't running, the host's Driver profile is copied into
it as a -Resolution window, and each run lands in runs\vm<id>-<stamp> with
runs\latest.txt pointing at it. At the end the VM is left running for the next series;
one that no series has used for $env:DSF_VM_IDLE_MINUTES (default 15; negative: never)
is powered off.

.EXAMPLE
.\tools\wsb\run-series.ps1 -Archives out\a.sp,out\b.sp -ProbeIds 304
.\tools\wsb\run-series.ps1 -OnHost -Archives out\a.sp -ProbeIds 304
.\tools\wsb\run-series.ps1 -Vm -Archives out\a.sp -ProbeIds 304
#>
param(
    [Parameter(Mandatory)] [string[]]$Archives,
    [string]$Override,            # game files to replace, repo-relative: 'Install\gui.sp=out\gui\gui.sp;media\Fonts.fchunk=out\gui\Fonts.fchunk';
                                  # root files too ('dsf_enhanced.asi=out\x\dsf_enhanced.asi;dsf_enhanced.ini=out\x\test.ini')
    [string]$Asi,                 # repo-relative plugin, e.g. out\asi\dsfcars.asi (its .ini is copied too)
    [switch]$NoAsi,               # run an archive past the vanilla reader without -Asi anyway (it crashes; see below)
    [switch]$NoHook,              # do not copy DriverNGHook.asi into the run folder (test dsfcars.asi's built-in Lua bootstrapper)
    [string]$LuaFiles,            # UserLuaScripts files replaced after the repo copy: 'dsfcars\hud.lua=out\x\hud.lua;dsfcars\ported.lua=out\x\dngvehicles.lua'
    [switch]$ArchiveOnly,         # an archive named dngvehicles.sp goes with its build's dngvehicles.lua and gui\ (each car's
                                  # vehicleStats entry, badge and plate) unless this is set (run-test.ps1)
    [string]$ProbeIds = '304',
    [int]$WaitSeconds = 60,
    [int]$ZoomPresses = 5,
    [int]$ShotSeconds = 10,
    [switch]$SpoolTrace,          # sample vehicle pool use and the shared read buffer with memory.csv
    [int]$BurstShots = 1,         # with -HoldMph or -DriveSeconds: shots per sample in quick succession (observe-NN-bK.png)
    [string]$AheadIds,
    [string]$TrafficIds,          # IDs for TrafficSpooler.RequestTrafficVehicles after the probe IDs (clonetest.lua); none of the probe IDs (the game traps: research/in-game-tests.md, "Traffic"); keeps traffic on
    [switch]$Traffic,             # leave traffic on during the probe (default: off, and the road cleared around each probe car)
    [int]$DriveSeconds = 0,       # hold the throttle this long in each cockpit view
    [string]$DriveKey = 'Up',
    [string]$HoldMph,             # e.g. '30,60,90': speeds forced in turn in each cockpit view
    [switch]$Damage,              # probe applies full visual damage 3 s into each chase view
    [switch]$DamagePanels,        # with -Damage: then opens (~6 s) and removes (~9 s) every panel
    [switch]$DamageSide,          # probe hits a parked side-on copy of each car (wing, door, quarter; clonetest.lua SIDE_COPY)
    [switch]$GlassLadder,         # probe damages each car in steps during its cockpit view (~21 s; glass crack states)
    [string]$Views,               # extra views after each chase view, ~6 s each: 'Bonnet,Bumper,left,right,front' (clonetest.lua)
    [int]$Palette = -1,           # paint palette entry of every probed car (clonetest.lua shaderParams[0]); -1: the game's pick
    [switch]$Ui,                  # keep the game's UI (HUD, prompts, minimap) in the shots; by default the probe hides it
                                  # (-MenuKeys keeps it too). Every probe shot gets a caption strip below the frame either way.
    [string[]]$Labels,            # one per archive, for the shot captions (e.g. before,after); default the archive's path
    [string[]]$Overlay,           # a mod's folder laid over the run's game folder before ours, one per archive ('' for none;
                                  # one folder alone goes with every archive), e.g. "$env:DSF_GAME_DIR\Felony_Rework_2.3_Hotfix_1",'';
                                  # read in place, copied into each -Vm run folder (run-test.ps1 -Overlay)
    [switch]$LightsDriveOnly,     # with -Lights: only the day and dark drives (no setLights phases)
    [switch]$Lights,              # lamp phases per car, two shots each (dsfcars\lightstest.lua); allow ~120 s per car
    [switch]$Dyno,                # standing-start runs (dsfcars\dyno.lua); analyse with src/dsfforza/harness/dyno.py
    [int]$BrakeSeconds = 6,
    [int]$DynoRuns = 2,
    [string]$DynoStart,           # 'x,y,z,heading'
    [string]$DynoScan,            # 'x,y,z;x,y,z;...': surface scan before the first car's runs (dyno.lua)
    [string]$DynoKeep,            # lane keeper mode per run, e.g. 'none,pulse:5'
    [string]$DynoKeys,            # key steps per run, e.g. 'Up:25,Down:6;Up:5,Up+Right:0.5,Down:5'
    [string]$MenuKeys,            # menu taps after -MenuTrigger appears in Driver.log, e.g. 'Enter:2,Right:1.5'
    [string]$MenuTrigger,
    [int]$MenuRounds,             # -MenuKeys this many times, each on a new -MenuTrigger line; key 'Reload' in it waits for the
                                  # world to go after a quit to the main menu and loads Story again (run-test.ps1)
    [int]$TapMs,                  # how long a tap holds its key (run-test.ps1; default 120 ms)
    [string]$QuitKeys,            # with Reload: keys from driving to the main menu, tapped (again) while the world is up
    [int]$StallSeconds = 120,     # Story stage: a load whose Driver.exe private bytes make no new high this long is hung
    [int]$StorySeconds = 900,     # Story stage: the cap for a slow but progressing load
    [int]$CpuGate = 70,           # before each game launch, wait until the host's competing CPU (processes above below-normal
                                  # priority) stays under this percent for 15 s; 0: don't wait
    [int]$CpuGateSeconds = 600,   # longest wait at the CPU gate; the run starts anyway after it
    [int]$RamGateSeconds = 2700,  # -Vm: longest wait at the RAM gate (the job pool's running jobs leaving the VM's RAM free,
                                  # research/batch.md "Job pool", "RAM"); 45 min, a conversion worker's time limit
    [switch]$OnHost,
    [switch]$Vm,
    [string]$VmId,                # with -Vm: this VM only (1, 2, or a name; vm-common.ps1)
    [string]$SaveIn,              # -Vm: host savegames folder (autosave.dat + optional side file) staged into the guest instead of the host profile's savegames
    [string]$SaveOut,             # -Vm: copy the guest's savegames folder here after a finished run (the run folder also keeps its copy in <runDir>\save\)
    [switch]$CopySave,            # copy the savegames folder into <runDir>\save even without -Asi (set automatically by -SaveIn / -SaveOut)
    [string]$GamePath = $env:DSF_GAME_DIR,
    [string]$HostRunPath,          # default: <game drive>\dsfforza-run (same volume, for hard links)
    [string]$Resolution = '1280x720'
)

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$outputHost = Join-Path $env:LOCALAPPDATA 'Temp\dsfforza-wsb'
$vmScript = Join-Path $PSScriptRoot 'vm.ps1'
$hostSession = Join-Path $PSScriptRoot 'host-session.ps1'
$runTest = Join-Path $PSScriptRoot 'guest\run-test.ps1'
. (Join-Path $PSScriptRoot 'guest\guest-game.ps1')   # the part of the game folder a guest gets
$hostState = Join-Path $outputHost 'host-session'
$pauseFlag = Join-Path $repo 'out\wsb-pause'
if ($OnHost -and $Vm) { throw '-OnHost and -Vm exclude each other' }
if (-not $OnHost) { $Vm = $true }
if ($OnHost -and ($SaveIn -or $SaveOut)) { throw '-SaveIn and -SaveOut are for -Vm only (never overwrite the host profile savegames)' }
$saveInFull = $null
if ($SaveIn) {
    $saveInFull = if ([IO.Path]::IsPathRooted($SaveIn)) { [IO.Path]::GetFullPath($SaveIn) } else { [IO.Path]::GetFullPath((Join-Path (Get-Location).Path $SaveIn)) }
    if (-not (Test-Path -LiteralPath $saveInFull -PathType Container)) { throw "-SaveIn: no folder $SaveIn" }
    if (-not (Test-Path -LiteralPath (Join-Path $saveInFull 'autosave.dat') -PathType Leaf)) { throw "-SaveIn: no autosave.dat in $SaveIn" }
}
$saveOutFull = $null
if ($SaveOut) {
    $saveOutFull = if ([IO.Path]::IsPathRooted($SaveOut)) { [IO.Path]::GetFullPath($SaveOut) } else { [IO.Path]::GetFullPath((Join-Path (Get-Location).Path $SaveOut)) }
    $hostProfileDir = [IO.Path]::GetFullPath((Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Ubisoft\Driver San Francisco')).TrimEnd('\')
    $saveOutNorm = $saveOutFull.TrimEnd('\')
    if ($saveOutNorm -eq $hostProfileDir -or $saveOutNorm.StartsWith("$hostProfileDir\", [StringComparison]::OrdinalIgnoreCase)) {
        throw "-SaveOut must not point into the host Driver profile ($hostProfileDir)"
    }
}
if ($Labels -and $Labels.Count -ne $Archives.Count) { throw "-Labels has $($Labels.Count) names for $($Archives.Count) archives" }
if ($Overlay -and $Overlay.Count -ne 1 -and $Overlay.Count -ne $Archives.Count) { throw "-Overlay has $($Overlay.Count) folders for $($Archives.Count) archives" }
foreach ($folder in @($Overlay | Where-Object { $_ })) { if (-not (Test-Path -LiteralPath $folder -PathType Container)) { throw "-Overlay: no folder $folder" } }

# run-test.ps1 options with the same name here are passed on as given, so a new option needs
# only its two param lines. Archive, Asi, Override and LuaFiles become guest paths (Get-GuestArgs), Overlay a copy per run;
# OnHost, Vm, GamePath, HostRunPath and Resolution are this script's own.
if (-not $GamePath) { throw 'Set DSF_GAME_DIR (or pass -GamePath) to your Driver: San Francisco folder, the one with Driver.exe.' }
if (-not $HostRunPath) { $HostRunPath = Join-Path ([IO.Path]::GetPathRoot($GamePath)) 'dsfforza-run' }

# The vanilla reader holds 1100 root entries and seeks below 2 GiB (research/spool-limits.md); a
# larger archive needs dsfcars.asi's [archive] module, which a run loads only with -Asi. Without it
# the game shows DriverNGHook's fatal-error dialog ~40 s into the load, so stop here,
# before waiting for a VM. tools\install.ps1 refuses such an install the same way.
if (-not $Asi -and -not $NoAsi) {
    foreach ($archive in $Archives) {
        $path = Join-Path $repo $archive.Trim()
        if (-not (Test-Path -LiteralPath $path)) { continue }   # Get-SeenPath reports it
        $stream = [IO.File]::OpenRead($path)
        try {
            $header = New-Object byte[] 16
            $entries = if ($stream.Read($header, 0, 16) -eq 16 -and [Text.Encoding]::ASCII.GetString($header, 0, 4) -eq 'CHNK') {
                [BitConverter]::ToUInt32($header, 8) } else { 0 }
            $bytes = $stream.Length
        } finally { $stream.Dispose() }
        if ($entries -and [BitConverter]::ToUInt32($header, 12) -eq 4) {
            throw "$archive needs -Asi with archive.vehicle_buffer_v1 for CHNK v4"
        }
        if ($entries -gt 1100 -or $bytes -ge 2GB) {
            throw ("$archive has $entries root entries and $([math]::Round($bytes / 1MB)) MB; the vanilla game reads at most 1100 " +
                   'entries and 2 GiB. Add -Asi out\asi\dsfcars.asi (tools\asi\build.ps1), or -NoAsi to run it without the plugin anyway.')
        }
    }
}
$seriesArgs = $PSBoundParameters
$ownParameters = $MyInvocation.MyCommand.Parameters
$passThrough = @((Get-Command $runTest).Parameters.Keys | Where-Object {
    $ownParameters.ContainsKey($_) -and $_ -notin 'Archive', 'Asi', 'Override', 'LuaFiles', 'Overlay', 'OnHost', 'SaveIn' })

# One series at a time: the guest runs one game and runs\latest.txt names the
# newest run, so concurrent series would read each other's results. Callers
# queue here (Windows releases the mutex if its owner dies, so it can't go stale).
# Each VM is a separate machine, so -Vm series queue per VM instead: a free VM of the
# pool, else the first to come free (vm-common.ps1 Enter-VmPool).
# (Two series can still both write runs\latest.txt; each reads back its own run folder
# right after starting it.)
$runMutex = New-Object System.Threading.Mutex($false, 'Local\dsfforza-wsb-run')
$script:ownsMutex = $false
$script:vmHeld = $null
$script:ramHold = $null   # the job pool RAM hold's path while this series holds one (Enter-RamHold)
$script:cpuHold = $null   # the job pool CPU hold's path while an archive's game loads (Enter-PoolHold)
function Enter-RunMutex([TimeSpan]$Timeout) {
    try { $script:ownsMutex = $runMutex.WaitOne($Timeout) } catch [System.Threading.AbandonedMutexException] { $script:ownsMutex = $true }
    return $script:ownsMutex
}
function Exit-RunMutex {
    if ($script:ownsMutex) { $runMutex.ReleaseMutex(); $script:ownsMutex = $false }
    if ($script:vmHeld) { Exit-VmMutexes $script:vmHeld.Mutexes; $script:vmHeld = $null }
}
if ($Vm) {
    . (Join-Path $PSScriptRoot 'vm-common.ps1')
    $pool = if ($VmId) { @(Get-VmPool -Select $VmId) } else { @(Get-VmPool) }
    if (-not $pool) { throw 'no test VM: build one with tools\wsb\vm-build.ps1, or set DSF_VMS' }
}

# Unless every archive's -Overlay brings its own plugins\DriverNGHook.asi, run-test.ps1 copies
# the pinned DriverNGHook from out\tools-dl\dnghook-0.7.2-fix2\plugins. Ensure it is cached
# here on the host before taking a VM slot so a missing download never wastes a VM launch.
$needsDefaultHook = $false
if (-not $NoHook) {
    for ($i = 0; $i -lt $Archives.Count; $i++) {
        $ov = if ($Overlay.Count -eq 1) { $Overlay[0] } elseif ($Overlay) { $Overlay[$i] } else { '' }
        if (-not $ov -or -not (Test-Path -LiteralPath (Join-Path $ov 'plugins\DriverNGHook.asi'))) {
            $needsDefaultHook = $true
            break
        }
    }
}
if ($needsDefaultHook) {
    $hookAsi = Join-Path $repo 'out\tools-dl\dnghook-0.7.2-fix2\plugins\DriverNGHook.asi'
    if (-not (Test-Path -LiteralPath $hookAsi)) {
        'fetching pinned DriverNGHook into out\tools-dl...'
        & uv run --project $repo dsff thirdparty fetch dnghook
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $hookAsi)) {
            throw "pinned DriverNGHook not cached at $hookAsi; run 'uv run dsff thirdparty fetch dnghook'"
        }
    }
}

if ($Vm) {
    $script:vmHeld = Enter-VmPool -Pool $pool -Timeout ([TimeSpan]::FromHours(3)) -Say { param($t) $t | Out-Host } `
        -Label "run-series $(Split-Path $repo -Leaf): $($Archives -join ', ')"
    if (-not $script:vmHeld) { throw "timed out waiting for a free VM ($(($pool | ForEach-Object Name) -join ', '))" }
    $vmTarget = $script:vmHeld.Vm
    Use-Vm $vmTarget
    "VM $($vmTarget.Id): $($vmTarget.Name)"
}
elseif (-not (Enter-RunMutex ([TimeSpan]::Zero))) {
    'waiting for another host series to finish...'
    if (-not (Enter-RunMutex ([TimeSpan]::FromHours(3)))) { throw 'timed out waiting for another host series' }
}

# -OnHost: the user's Driver profile and speakers (tools\wsb\host-session.ps1). Enter starts a
# watcher that restores them if this series is killed; Restore runs at the end and before a pause.
$script:inHostSession = $false
function Enter-HostSession {
    $script:inHostSession = $true   # first: Restore undoes a half-done Enter too
    & $hostSession Enter -Resolution $Resolution -SeriesId $PID -RunPath $HostRunPath
}
function Exit-HostSession {
    if ($script:inHostSession) { & $hostSession Restore; $script:inHostSession = $false }
}
function Wait-HostPause {
    # Host runs take over the user's screen: while out\wsb-pause exists (the user is on the PC),
    # wait with their profile and speakers back and without holding the mutex, then go on.
    # Checked before every run. Delete the file to let runs go.
    if (-not (Test-Path $pauseFlag)) { return }
    $resume = $script:inHostSession
    Exit-HostSession
    while (Test-Path $pauseFlag) {
        Exit-RunMutex
        "host runs paused ($pauseFlag exists); waiting..."
        while (Test-Path $pauseFlag) { Start-Sleep -Seconds 15 }
        [void](Enter-RunMutex ([TimeSpan]::FromMilliseconds(-1)))
    }
    if ($resume) { Enter-HostSession }
}
function Restore-DeadHostSession {
    # A killed -OnHost series leaves the profile windowed and the speakers muted until its
    # watcher restores them; after a reboot that never happens, so any series tries too,
    # when no host series runs.
    if (-not (Test-Path (Join-Path $hostState 'complete')) -and -not (Test-Path (Join-Path $hostState 'muted.txt'))) { return }
    $hostMutex = $runMutex; $taken = $false
    if ($Vm) {
        $hostMutex = New-Object System.Threading.Mutex($false, 'Local\dsfforza-wsb-run')
        try { $taken = $hostMutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $taken = $true }
        if (-not $taken) { return }
    }
    try { & $hostSession Restore; '  restored the Driver profile and speakers a killed -OnHost series left' }
    catch { "  host session not restored: $($_.Exception.Message)" }
    finally { if ($taken) { $hostMutex.ReleaseMutex() } }
}

# Repo-relative path -> the path the test script sees (C:\Repo in the VM).
$repoSeen = if ($OnHost) { $repo } else { 'C:\Repo' }
function Get-SeenPath([string]$path) {
    $full = (Resolve-Path (Join-Path $repo $path.Trim())).Path
    "$repoSeen\$($full.Substring($repo.Length).TrimStart('\'))"
}
function Get-SeenPairs([string]$pairs) {
    # 'key=repo path;...' -> 'key=seen path;...' (-Override, -LuaFiles)
    @(foreach ($pair in ($pairs -split ';' | Where-Object { $_ })) {
        $name, $path = $pair -split '=', 2
        "$($name.Trim())=$(Get-SeenPath $path)"
    }) -join ';'
}

function Get-GuestArgs([string]$archive, [int]$index) {
    # run-test.ps1's arguments for one archive, by name; run-series' own defaults always go.
    $values = [ordered]@{ Archive = (Get-SeenPath $archive); Hook = (-not $NoHook); Probe = $true
        ProbeIds = $ProbeIds; ZoomPresses = $ZoomPresses; ShotSeconds = $ShotSeconds; WaitSeconds = $WaitSeconds }
    $values.ShotLabel = if ($Labels -and $index -ge 0 -and $index -lt $Labels.Count) { "$($Labels[$index]): $($archive.Trim())" } else { $archive.Trim() }
    foreach ($name in $passThrough) { if ($seriesArgs.ContainsKey($name)) { $values[$name] = $seriesArgs[$name] } }
    if ($Asi) { $values.Asi = Get-SeenPath $Asi }
    if ($Override) { $values.Override = Get-SeenPairs $Override }   # game files, repo-relative replacements
    if ($LuaFiles) { $values.LuaFiles = Get-SeenPairs $LuaFiles }   # UserLuaScripts files
    return $values
}

function ConvertTo-ArgList($values, [switch]$CommandLine) {
    # -Name value ...; a switch is -Name alone (or nothing when false). -CommandLine: the list is
    # joined with spaces into one command line (wsb exec, the VM's wrapper script), so values
    # with spaces or quotes are quoted the way powershell.exe -File splits its arguments.
    foreach ($name in $values.Keys) {
        $value = $values[$name]
        if ($value -is [switch] -or $value -is [bool]) { if ($value) { "-$name" }; continue }
        $text = "$value"
        if ($text -eq '') { continue }   # as if not given
        "-$name"
        if ($CommandLine -and $text -match '[\s"]') {
            '"' + (($text -replace '(\\*)"', '$1$1\"') -replace '(\\+)$', '$1$1') + '"'
        } else { $text }
    }
}

function Confirm-Vm {
    # Start the VM headless if needed (also sets the guest display and mutes it), point its
    # C:\Repo at this checkout (a git worktree's builds and scripts, not the main checkout's),
    # then copy the host's Driver profile into it as a -Resolution window.
    # Start's notes (settings written, a slow session restarted) are shown; "<name> ready" isn't.
    & $vmScript Start -Vm $vmTarget.Id | Where-Object { $_ -notmatch ' ready; host output' }
    & $vmScript Share -Vm $vmTarget.Id -RepoPath $repo | Out-Null
    & $vmScript Exec -Vm $vmTarget.Id -Script C:\Repo\tools\wsb\guest\setup-vm.ps1 -TimeoutSeconds 300 `
        -Arguments @('-Phase', 'Profile', '-Resolution', $Resolution, '-Tag', $vmTarget.Name) -RetryTransient | Out-Null
}

# -Vm: root files each run takes from the host game folder rather than the guest's C:\Game.
$hostRootFiles = 'dsf_enhanced.asi', 'dsf_enhanced.ini'
$script:hostRootHashes = $null
$script:driftSaid = $false
function Get-HostRootHashes {
    # SHA-256 of the host game folder's root files a guest gets (guest\guest-game.ps1), once per
    # series: the guest's C:\Game should have the same (result.json "gameRoot").
    if ($null -eq $script:hostRootHashes) {
        $script:hostRootHashes = @{}
        Get-ChildItem -LiteralPath $GamePath -File | Where-Object { $_.Extension -notin '.log', '.dmp' -and (Test-GuestGameFile $_.Name) } |
            ForEach-Object { $script:hostRootHashes[$_.Name.ToLower()] = (Get-FileHash -LiteralPath $_.FullName).Hash }
    }
    return $script:hostRootHashes
}
function Show-GpuMemory($r) {
    # -Vm: the guest's GPU memory is the VM's graphics memory (svga.graphicsMemoryKB of the session).
    # At it the game's device is lost and Reset: the window comes back framed at 1280x720 and the world
    # pauses; with a d3d9.dll proxy the frames stayed black for good (issue #610). Say so.
    if (-not $Vm -or -not $r.memory -or -not $r.memory.maxGpuSharedMB) { return }
    $kb = if ($script:vmSession -and $script:vmSession['svga.graphicsMemoryKB']) { $script:vmSession['svga.graphicsMemoryKB'] } else { $VmSettings['svga.graphicsMemoryKB'] }
    $capMB = [int]$kb / 1024
    if ($r.memory.maxGpuSharedMB -ge $capMB - 16) {
        "  WARNING: the guest's GPU memory reached the VM's $capMB MB (peak $($r.memory.maxGpuSharedMB) MB): frames after it" +
            " can be black (research/in-game-tests.md, 'Guest GPU memory'); memory.csv has when"
    }
}
function Show-GameFiles($r) {
    # The dsf_enhanced the run used; with -Vm, root files of the guest's C:\Game that differ from
    # the host's (said once per series).
    $e = $r.dsfEnhanced
    $short = { param($hash) if ($hash) { "$hash".Substring(0, 8) } else { 'none' } }
    if ($e) { "  dsf_enhanced.asi $(& $short $e.asi) ($($e.asiFrom)), ini $(& $short $e.ini) ($($e.iniFrom))" }
    if (-not $Vm -or -not $r.gameRoot -or $script:driftSaid) { return }
    $guest = @{}
    foreach ($p in $r.gameRoot.PSObject.Properties) { $guest[$p.Name.ToLower()] = $p.Value }
    $hostHashes = Get-HostRootHashes
    $differ = @(@($hostHashes.Keys) + @($guest.Keys) | Sort-Object -Unique |
        Where-Object { $_ -notin $hostRootFiles -and $hostHashes[$_] -ne $guest[$_] })
    if ($differ) {
        $script:driftSaid = $true
        "  WARNING: the guest's C:\Game differs from the host game folder in $($differ -join ', '); refresh it" +
            " (waits for the VM's series): tools\wsb\vm-build.ps1 -Step Provision -Vm $($vmTarget.Id)"
    }
}

$resultSeconds = [math]::Max(600, $WaitSeconds + 420 + [math]::Max(0, $StorySeconds - 150))

function Get-HostCpu([double]$Seconds = 5) {
    # Host CPU over $Seconds as a percent of all logical processors, from per-process CPU time:
    # total, and "competing", i.e. without Idle and BelowNormal priority processes (builds and
    # surveys run at Idle and yield to the VMs). A process whose priority can't be read (vmware-vmx
    # and other elevated ones) counts as competing; the other VM's game is competition too.
    $sample = { $t = @{}; foreach ($p in Get-Process) {
            $cpu = $p.TotalProcessorTime.TotalSeconds; if ($null -eq $cpu) { continue }
            $low = $false; try { $low = $p.PriorityClass -in 'Idle', 'BelowNormal' } catch { }
            $t[$p.Id] = @($cpu, $low) }
        $t }
    $a = & $sample; Start-Sleep -Milliseconds ([int]($Seconds * 1000)); $b = & $sample
    $total = 0.0; $competing = 0.0
    foreach ($id in $b.Keys) {
        if (-not $a.ContainsKey($id) -or $id -eq 0) { continue }
        $d = $b[$id][0] - $a[$id][0]
        $total += $d; if (-not $b[$id][1]) { $competing += $d }
    }
    $scale = 100 / ($Seconds * [Environment]::ProcessorCount)
    [pscustomobject]@{ Total = [math]::Round($total * $scale); Competing = [math]::Round($competing * $scale) }
}

function Enter-PoolHold {
    # The job pool every build and survey on this PC shares (src\dsfforza\build\jobpool.py):
    # while this run's game loads, the pool hands out the VM's vCPUs ($VmSettings numvcpus)
    # fewer slots, all of them for a host run. The pool ends the hold when the run's
    # events.json says the Story world is ready, it has a result.json, at "until", or when
    # this process is gone. Returns the hold's CPUs (0: no pool).
    $folder = if ($env:DSFFORZA_POOL) { $env:DSFFORZA_POOL } else { Join-Path $env:LOCALAPPDATA 'dsfforza\pool' }
    if ($folder -match '^(off|0)$') { return 0 }
    $holds = Join-Path $folder 'holds'
    New-Item -ItemType Directory -Force -Path $holds | Out-Null
    Get-ChildItem -LiteralPath $holds -Filter "series-$PID-*.json" -ErrorAction SilentlyContinue | Remove-Item -ErrorAction SilentlyContinue
    $cpus = if ($Vm) { [int]$VmSettings['numvcpus'] } else { [Environment]::ProcessorCount }
    $now = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $runsDir = Join-Path $outputHost 'runs'
    $prefix = if ($Vm) { "vm$($vmTarget.Id)-" } else { 'host-' }
    # Exclude prior run folders already on disk (e.g. archive 1 of a multi-archive series whose
    # mtime was just bumped by result.json / cpu-gate.txt / overlay cleanup) so _world_ready does
    # not immediately unlink this archive's CPU hold.
    $cutoff = [DateTimeOffset]::FromUnixTimeSeconds($now - 300).UtcDateTime
    $ignore = [string[]]@(Get-ChildItem -LiteralPath $runsDir -Directory -Filter "$prefix*" -ErrorAction SilentlyContinue |
        Where-Object { $_.LastWriteTimeUtc -ge $cutoff -or $_.CreationTimeUtc -ge $cutoff } |
        ForEach-Object Name)
    $hold = [ordered]@{ pid = $PID; since = $now; until = $now + $CpuGateSeconds + $StorySeconds + 600; cpus = $cpus
        runs = $runsDir; prefix = $prefix; ignore = $ignore }
    $script:cpuHold = Join-Path $holds "series-$PID-$now.json"
    $hold | ConvertTo-Json | Set-Content -LiteralPath $script:cpuHold -Encoding UTF8
    $script:poolFolder = $folder
    $cpus
}

function Exit-PoolHold {
    if ($script:cpuHold) { Remove-Item -LiteralPath $script:cpuHold -ErrorAction SilentlyContinue; $script:cpuHold = $null }
}

function Enter-RamHold {
    # -Vm: the job pool's RAM hold for this series' VM (src\dsfforza\build\jobpool.py, "RAM holds"):
    # holds\ram-<pid>-<time>.json naming the .vmx. While it lasts the pool reserves what the VM
    # still needs (jobpool.VM_RAM less its processes' working set) and grants no job against it.
    # It lasts the whole series: the series removes it as it ends (the finally block, before it
    # lets go of the VM), and the pool ends it at "until" or when this process is gone (a series
    # killed). $PID alone isn't the series' life: from an interactive PowerShell it is the
    # session's. UTF-8, as holds() reads it (utf-8-sig): the .vmx path may hold any character.
    # Returns the hold's file name ($null: no pool).
    $folder = if ($env:DSFFORZA_POOL) { $env:DSFFORZA_POOL } else { Join-Path $env:LOCALAPPDATA 'dsfforza\pool' }
    if ($folder -match '^(off|0)$') { return $null }
    $holds = Join-Path $folder 'holds'
    New-Item -ItemType Directory -Force -Path $holds | Out-Null
    Get-ChildItem -LiteralPath $holds -Filter "ram-$PID-*.json" -ErrorAction SilentlyContinue | Remove-Item -ErrorAction SilentlyContinue
    $now = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $name = "ram-$PID-$now.json"
    $script:ramHold = Join-Path $holds $name
    [ordered]@{ pid = $PID; since = $now; until = $now + 24 * 3600; cpus = 0; vmx = $vmTarget.Vmx } |
        ConvertTo-Json | Set-Content -LiteralPath $script:ramHold -Encoding UTF8
    $name
}

function Wait-RamGate {
    # -Vm, before the VM is started or used: hold its RAM (Enter-RamHold), then wait until the
    # pool says it fits (`dsff jobpool vm-gate`: the host's available RAM less what the running
    # jobs may still take, the spare and earlier holds' VMs), at most -RamGateSeconds. No new job
    # starts against the hold meanwhile, so the wait is the running jobs' rest. Returns the line to log.
    if ($RamGateSeconds -le 0) { return $null }
    $name = Enter-RamHold
    if (-not $name) { return $null }
    $start = Get-Date; $said = $false; $last = ''
    while ($true) {
        # uv writes venv/sync/progress messages to stderr; under PowerShell 5.1 'Stop', 2>$null
        # would turn the first stderr line into a terminating NativeCommandError.
        $prevErr = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            $last = (& uv run --project $repo dsff jobpool vm-gate --hold $name 2>$null | Select-Object -Last 1)
            $code = $LASTEXITCODE
        } finally { $ErrorActionPreference = $prevErr }
        $waited = [math]::Round(((Get-Date) - $start).TotalSeconds)
        if ($code -eq 0) { return "RAM gate: passed after $waited s ($last)" }
        if ($code -ne 1) { return "RAM gate: jobpool vm-gate failed (exit $code); going on" }
        if ($waited -ge $RamGateSeconds) { return "RAM gate: $last after $waited s; starting anyway" }
        if (-not $said -or $waited % 300 -lt 10) { "  RAM gate: $last; waiting for the job pool's running jobs" | Write-Host; $said = $true }
        Start-Sleep -Seconds 10
    }
}

function Get-PoolSlots {
    # [busy slots, CPUs the live holds reserve] of the job pool: a slot is busy while a process
    # holds a lock on its file at byte 1 GiB (jobpool.LOCK_AT).
    $busy = 0; $reserved = 0
    foreach ($f in Get-ChildItem -LiteralPath $script:poolFolder -Filter 'slot-*.lock' -ErrorAction SilentlyContinue) {
        try {
            $fs = [IO.File]::Open($f.FullName, 'Open', 'ReadWrite', 'ReadWrite')
            try { $fs.Lock(1GB, 1); $fs.Unlock(1GB, 1) } catch { $busy++ } finally { $fs.Dispose() }
        } catch { }
    }
    foreach ($h in Get-ChildItem -LiteralPath (Join-Path $script:poolFolder 'holds') -Filter '*.json' -ErrorAction SilentlyContinue) {
        try { $j = Get-Content -LiteralPath $h.FullName -Raw | ConvertFrom-Json
            if ((Get-Process -Id $j.pid -ErrorAction SilentlyContinue) -and $j.until -gt [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()) { $reserved += [int]$j.cpus } } catch { }
    }
    @($busy, $reserved)
}

function Wait-CpuGate {
    # On a busy host the game's load slows to a crawl in the VM (the guest gets little
    # CPU). Hold the job pool (Enter-PoolHold), then wait until three 5 s samples in a row have
    # the competing CPU under -CpuGate and the pool's busy slots leave the holds' CPUs free, at
    # most -CpuGateSeconds. Returns the line to log.
    if ($CpuGate -le 0) { return $null }
    $held = Enter-PoolHold
    $start = Get-Date; $calm = 0; $last = $null; $pool = ''
    while ($true) {
        $last = Get-HostCpu 5
        $slotsFree = $true
        if ($held) {
            $busy, $reserved = Get-PoolSlots
            $slotsFree = $busy -le [math]::Max(0, [Environment]::ProcessorCount - $reserved)
            $pool = ", job pool $busy busy, $reserved CPUs held"
        }
        $calm = if ($last.Competing -lt $CpuGate -and $slotsFree) { $calm + 1 } else { 0 }
        $waited = [math]::Round(((Get-Date) - $start).TotalSeconds)
        if ($calm -ge 3) { return "CPU gate: passed after $waited s (competing $($last.Competing) %, total $($last.Total) %$pool)" }
        if ($waited -ge $CpuGateSeconds) { return "CPU gate: competing CPU still $($last.Competing) % (total $($last.Total) %$pool) after $waited s; starting anyway" }
        if ($calm -eq 0 -and ($waited -lt 10 -or $waited % 60 -lt 5)) { "  CPU gate: competing $($last.Competing) %, total $($last.Total) %$pool; waiting" | Write-Host }
    }
}

function Test-LoadFailure($r) {
    # A run that never got the Story world up: stalled, capped, crashed or exited while loading.
    $r.stage -eq 'story' -and ($r.storyStalled -or $r.crashed -or "$($r.error)" -match 'Story world not ready|exited in the frontend')
}
try {
    if (-not $OnHost) { Restore-DeadHostSession }
    if ($OnHost) { Wait-HostPause; Enter-HostSession }
    else { $ramGate = Wait-RamGate; if ($ramGate) { "  $ramGate" }; Confirm-Vm }
    # Each archive once; a run that fails while the world loads is retried once,
    # right after, from a new game start.
    $queue = [System.Collections.Generic.List[object]]::new()
    for ($ai = 0; $ai -lt $Archives.Count; $ai++) { $queue.Add([pscustomobject]@{ Archive = $Archives[$ai]; Index = $ai; Retry = $false }) }
    for ($qi = 0; $qi -lt $queue.Count; $qi++) {
        $archive = $queue[$qi].Archive
        if ($OnHost) { Wait-HostPause }
        try {
        $gate = Wait-CpuGate
        if ($gate) { "  $gate" }
        $guestValues = Get-GuestArgs $archive $queue[$qi].Index
        $overlayDir = if ($Overlay.Count -eq 1) { $Overlay[0] } elseif ($Overlay) { $Overlay[$queue[$qi].Index] }
        if ($OnHost) {
            # Same script, run here and waited for.
            $runDir = Join-Path $outputHost "runs\host-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
            New-Item -ItemType Directory -Force -Path $runDir | Out-Null
            Set-Content (Join-Path $outputHost 'runs\latest.txt') $runDir
            if ($overlayDir) { $guestValues.Overlay = (Resolve-Path -LiteralPath $overlayDir).Path }   # read in place
            $hostArgs = @(ConvertTo-ArgList $guestValues) + @('-OnHost', '-RunDir', $runDir,
                '-GameDir', $GamePath, '-RepoDir', $repo, '-OutputDir', $outputHost, '-RunPath', $HostRunPath)
            # Under PowerShell 5.1 'Stop', *>> turns any child stderr line into a terminating
            # NativeCommandError and would abort the series before reading result.json.
            $prevErr = $ErrorActionPreference
            $ErrorActionPreference = 'Continue'
            try {
                & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $runTest @hostArgs *>> (Join-Path $runDir 'host.log')
            } finally { $ErrorActionPreference = $prevErr }
        }
        else {
            # Same script in the VM's desktop session, waited for; the guest writes straight into
            # this run folder through C:\Output (a shared folder). Repo files are copied into the
            # run folder rather than linked across the shared folder.
            $stamp = "vm$($vmTarget.Id)-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
            $runDir = Join-Path $outputHost "runs\$stamp"
            New-Item -ItemType Directory -Force -Path $runDir | Out-Null
            Set-Content (Join-Path $outputHost 'runs\latest.txt') $runDir
            # The host game folder's current dsf_enhanced.asi and .ini, copied into the run folder:
            # the guest's C:\Game is a copy from when the VM was provisioned and goes stale.
            # -Override still wins. result.json "dsfEnhanced" has the hashes.
            $hostGame = New-Item -ItemType Directory -Force -Path (Join-Path $runDir 'host-game')
            foreach ($name in $hostRootFiles) {
                $path = Join-Path $GamePath $name
                if (Test-Path -LiteralPath $path) { Copy-Item -LiteralPath $path -Destination $hostGame.FullName }
            }
            # -Overlay: a copy of the mod's folder in the run folder, which the guest reads as C:\Output.
            if ($overlayDir) {
                Copy-Item -LiteralPath $overlayDir -Destination (Join-Path $runDir 'overlay') -Recurse
                $guestValues.Overlay = "C:\Output\runs\$stamp\overlay"
            }
            # -SaveIn: copy into the run folder so the guest stages it before Driver.exe starts
            # (also across a VM restart or load retry), leaving the host profile untouched.
            if ($saveInFull) {
                $stageSave = New-Item -ItemType Directory -Force -Path (Join-Path $runDir 'save-in')
                Get-ChildItem -LiteralPath $saveInFull -File | Copy-Item -Destination $stageSave.FullName -Force
                $guestValues.SaveIn = "C:\Output\runs\$stamp\save-in"
            }
            if ($saveOutFull -or $saveInFull) { $guestValues.CopySave = $true }
            # The VM's settings as its session runs with them (vmware.log), beside the run's results.
            $script:vmSession = Get-VmSessionSettings
            $script:vmSession | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runDir 'vm.json') -Encoding ASCII
            $vmArgs = @(ConvertTo-ArgList $guestValues -CommandLine) + @('-RunDir', "C:\Output\runs\$stamp", '-CopyRepoFiles',
                '-GameRootFrom', "C:\Output\runs\$stamp\host-game")
            $timeout = $resultSeconds + 300
            $guestKept = $false
            try { & $vmScript Exec -Vm $vmTarget.Id -Script C:\Repo\tools\wsb\guest\run-test.ps1 -Arguments $vmArgs -TimeoutSeconds $timeout | Out-Null }
            catch {
                if (Test-Path (Join-Path $runDir 'result.json')) { "  vm exec: $($_.Exception.Message)" }
                elseif ((Test-Path (Join-Path $runDir 'events.json')) -and (Test-VmRunning)) {
                    # The guest's run-test.ps1 started and writes through C:\Output whether vmrun still
                    # reaches VMware Tools or not (their heartbeat drops while the host pages). A second
                    # run-test in the same folder would stop this one's game and overwrite its results
                    # (vm1-20261114-052005), so wait for its result.json below instead.
                    "  vm exec: $($_.Exception.Message); the guest's run had started, waiting for its result"
                    $guestKept = $true
                }
                else {
                    # The VM died or was stopped: bring it up again and retry once.
                    "  vm exec failed ($($_.Exception.Message)); restarting the VM"
                    Confirm-Vm
                    & $vmScript Exec -Vm $vmTarget.Id -Script C:\Repo\tools\wsb\guest\run-test.ps1 -Arguments $vmArgs -TimeoutSeconds $timeout | Out-Null
                }
            }
        }
        $result = Join-Path $runDir 'result.json'
        $deadline = (Get-Date).AddSeconds($resultSeconds)
        while (-not (Test-Path $result) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 3 }
        "=== $archive -> $runDir"
        if (-not (Test-Path $result)) {
            "  no result after $resultSeconds s"
            if ($Vm -and $guestKept) {
                # That run-test may still be going in the guest; another one would rebuild C:\Run and
                # stop its game. vmrun can't reach the guest to stop it, so end the series here.
                "  the guest's run may still be going and vmrun can't reach it: ending the series"
                break
            }
            continue
        }
        if ($Vm -and $overlayDir) {
            # The run's copy of -Overlay (a full roster's is 4.3 GB) has done its job once the run has a
            # result: the guest laid it into C:\Run, and result.json "overlay" says what it held. The
            # source folder stays.
            Set-Content -LiteralPath (Join-Path $runDir 'overlay.txt') (Resolve-Path -LiteralPath $overlayDir).Path
            Remove-Item -LiteralPath (Join-Path $runDir 'overlay') -Recurse -Force -ErrorAction SilentlyContinue
        }
        if ($gate) { Set-Content (Join-Path $runDir 'cpu-gate.txt') $gate }
        $r = Get-Content $result -Raw | ConvertFrom-Json
        "  stage=$($r.stage) crashed=$([bool]$r.crashed) error=$($r.error)"
        if ($r.unpause) { "  the world was paused after the go; $($r.unpause) Esc (events.json, paused-NN.png)" }
        Show-GameFiles $r
        if ($Vm -and $script:vmSession.Count) {
            $mem = $r.memory
            "  VM: $($script:vmSession['memsize']) MB RAM, $([int]$script:vmSession['svga.graphicsMemoryKB'] / 1024) MB graphics memory" +
                $(if ($mem) { "; peaks: GPU $($mem.maxGpuSharedMB) MB, Driver.exe private $($mem.driverPeakPrivateMB) MB, guest used $($mem.peakUsedMB) MB (min available $($mem.minAvailableMB) MB)" } else { '' })
        }
        Show-GpuMemory $r
        $retrying = $false
        if ((Test-LoadFailure $r) -and -not $queue[$qi].Retry) {
            "  the world didn't load; retrying once"
            $queue.Insert($qi + 1, [pscustomobject]@{ Archive = $archive; Index = $queue[$qi].Index; Retry = $true })
            $retrying = $true
        }
        if ($Vm -and $saveOutFull -and -not $retrying) {
            $runSave = Join-Path $runDir 'save'
            if ($r.stage -eq 'finished' -and -not $r.crashed -and -not $r.error -and
                (Test-Path -LiteralPath (Join-Path $runSave 'autosave.dat') -PathType Leaf)) {
                New-Item -ItemType Directory -Force -Path $saveOutFull | Out-Null
                Get-ChildItem -LiteralPath $saveOutFull -File -ErrorAction SilentlyContinue | Remove-Item -Force
                Get-ChildItem -LiteralPath $runSave -File | Copy-Item -Destination $saveOutFull -Force
                $exported = @(Get-ChildItem -LiteralPath $saveOutFull -File | ForEach-Object Name | Sort-Object)
                "  save exported -> $saveOutFull ($($exported -join ', '))"
            } else {
                "  WARNING: -SaveOut not exported (stage=$($r.stage), crashed=$([bool]$r.crashed), error=$($r.error))"
            }
        }
        $r.probeLines | Where-Object { $_ -match 'id \d+:' -and $_ -notmatch 'cockpit t\d+ speed' -and $_ -notmatch '\] dy \d' } | ForEach-Object { "  $_" }
        $speeds = @($r.probeLines | Where-Object { $_ -match 'cockpit t\d+ speed ([\d.]+) m/s ([\d.]+) mph' } |
            ForEach-Object { [double]($_ -replace '.* ([\d.]+) mph.*', '$1') })
        if ($speeds.Count) { "  $($speeds.Count) speed samples in cockpit view, top $(($speeds | Measure-Object -Maximum).Maximum) mph" }
        } finally { Exit-PoolHold }
    }
} finally {
    try {
        Exit-HostSession
        if ($Vm) {
            # Back to the main checkout (the first worktree), which series from there expect.
            $main = ((git -C $repo worktree list --porcelain) | Where-Object { $_ -like 'worktree *' } |
                Select-Object -First 1).Substring(9) -replace '/', '\'
            if ($main -and (Resolve-Path $main).Path -ne $repo) {
                try { & $vmScript Share -Vm $vmTarget.Id -RepoPath $main | Out-Null } catch { "  C:\Repo not pointed back at ${main}: $($_.Exception.Message)" }
            }
        }
    } finally {
        $idle = -1
        if ($Vm) {
            # Arm the idle stop: a hidden vm.ps1 StopIdle powers the VM off unless a series uses
            # it within the idle time (that series re-arms it with a new stamp).
            try {
                $idle = Get-VmIdleMinutes
                $stampFile = Join-Path $VmOutputHost "vm\$($vmTarget.Name)\last-series.txt"
                New-Item -ItemType Directory -Force -Path (Split-Path $stampFile) | Out-Null
                $seriesStamp = [guid]::NewGuid().ToString('N')
                Set-Content -LiteralPath $stampFile $seriesStamp
            } catch { $idle = -1; "  idle stop not armed: $($_.Exception.Message)" }
        }
        # Both holds go before the VM does: a later series' holds are the only ones then, and
        # in an interactive PowerShell session $PID stays alive after the series exits or aborts.
        Exit-PoolHold
        if ($script:ramHold) { Remove-Item -LiteralPath $script:ramHold -ErrorAction SilentlyContinue; $script:ramHold = $null }
        Exit-RunMutex
        if ($idle -ge 0) { Start-Detached $vmScript "StopIdle -Vm $($vmTarget.Id) -IdleMinutes $idle -Stamp $seriesStamp" }
    }
}
