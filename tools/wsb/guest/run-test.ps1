<#
Runs inside the test VM as the logged-in user (or on the host with -OnHost).

Builds C:\Run from the read-only game at C:\Game: root files are copied,
directories are junctions, except Install (per-file symlinks, with
dngvehicles.sp pointing at -Archive for v3, vanilla plus a plugin redirect for v4), Common (UserLuaScripts holds the
probe when -Probe) and plugins (DriverNGHook when -Hook). Launches Driver,
presses Enter until the Story world has loaded, then waits for the probe
to finish, taking screenshots. Results go to C:\Output\runs\<stamp>\.

-Overlay <folder> lays another mod over the run folder, as a player who installed that mod
and then ours would have it (below, "-Overlay"; research/felony-rework.md, "In-game check").

-OnHost runs the same steps on the host (tools/wsb/run-series.ps1 -OnHost):
-GameDir, -RepoDir, -OutputDir and -RunPath replace C:\Game, C:\Repo, C:\Output
and C:\Run; file links fall back to hard links or copies without the symlink
privilege, and no key goes to a window that isn't the game's.

-DriveSeconds N holds the accelerate key (DSF's default, the Up arrow; -DriveKey W
for W) from the moment the probe puts the player in a car until N seconds after
its cockpit view shows up in Driver.log (which lags by seconds), so the needles
move. The probe then keeps the cockpit view longer and logs the
car's speed; each screenshot's event in events.json carries the latest speed
line. -HoldMph '30,60,90' makes the probe force those speeds in turn as well.
#>
param(
    [string]$Archive = 'C:\Game\Install\dngvehicles.sp',
    [string]$Override,   # 'Install\gui.sp=C:\Repo\out\x\gui.sp;media\Fonts.fchunk=...': game files replaced by links;
                         # a root file ('dsf_enhanced.asi=...', 'dsf_enhanced.ini=...') is copied over the run copy
    [switch]$Hook,
    [string]$Asi,        # guest path of a plugin .asi copied into plugins with the .ini beside it; plugins\*.log is collected
    [string]$LuaFiles,   # 'dsfcars\hud.lua=C:\Repo\out\x\hud.lua;...': UserLuaScripts files replaced after the repo copy (-Probe)
    [switch]$ArchiveOnly, # only the archive, not its build's dngvehicles.lua and gui\ (below: "The build's files")
    [string]$Overlay,    # a mod's folder (its game-folder tree) laid over the run folder, then ours over it as
                         # tools\install.ps1 -Force lays them (below, "-Overlay"); result.json "overlay"
    [switch]$Probe,
    [int]$WaitSeconds = 120,
    [int]$ZoomPresses = 0,
    [int]$ShotSeconds = 10, # screenshot interval while observing
    [int]$BurstShots = 1, # with -HoldMph or -DriveSeconds: shots per sample, as fast as they save (observe-NN-b2.png...; shimmer, flicker)
    [string]$ProbeIds,   # comma-separated, e.g. 266,304
    [string]$TrafficIds, # comma-separated IDs for TrafficSpooler.RequestTrafficVehicles (keeps traffic on)
    [switch]$Traffic,    # probe: leave traffic, parked cars and interesting vehicles on; by default clonetest.lua
                         # switches them off and clears the road around each probe car (no incidental crash damage)
    [string]$AheadIds,   # comma-separated IDs spawned in front without zapping
    [switch]$KeepRunning,
    [string]$RunDir,
    [int]$DriveSeconds = 0,
    [ValidateSet('Up', 'W', 'Left', 'Right')] [string]$DriveKey = 'Up',  # Left/Right: steer in place (wheel and hands)
    [string]$HoldMph,    # comma-separated mph, forced in turn in cockpit view
    [switch]$Damage,     # probe: GameVehicleResource.fullVisualDamage on each car in chase view (research/damage.md)
    [switch]$DamagePanels, # with -Damage: then forceOpenPanels (~6 s) and removeAllPanels (~9 s) in the same view
    [switch]$DamageSide, # probe: a parked side-on copy of each car takes applyDamage hits (wing, door, quarter) in chase view
    [switch]$GlassLadder, # probe: damage in steps during each cockpit view (clonetest.lua GLASS_STEPS, ~21 s)
    [string]$Views,      # probe: extra views after the chase view, ~6 s each: camera modes (Bonnet, Bumper) and fixed
                         # cameras on the driver's seat (left, right, front), the tailgate (rear), the tailpipes (exhaust), the left wheels
                         # (wheels), the front left wheel (fq, lock), the headlamps (nose) and the rear deck from above (deck), e.g. 'Bonnet,Bumper,left'
    [int]$Palette = -1,  # probe: paint palette entry of every probed car (shaderParams[0]); -1: the game's pick
    [switch]$Ui,         # probe: keep the game's UI (HUD, prompts, minimap) in the shots; by default clonetest.lua hides it
                         # from the first spawn on (-MenuKeys keeps it too: the garage menus are UI)
    [string]$ShotLabel,  # probe: the archive's name in each shot's caption (run-series.ps1 -Labels); default its path
    [switch]$LightsDriveOnly, # with -Lights: only the day and dark drives, no setLights phases
    [switch]$Lights,     # probe: lamp phases per car (dsfcars\lightstest.lua, research/lights.md); the harness
                         # picks each phase through dsfcars\lightsync.lua and saves lights-<id>-<k>a/b.png
    [switch]$Dyno,       # probe: standing-start runs on a straight (dsfcars\dyno.lua); per run the harness holds
                         # the throttle DriveSeconds, then the brake (Down) BrakeSeconds
    [int]$BrakeSeconds = 6,
    [int]$DynoRuns = 2,
    [string]$DynoStart,  # 'x,y,z,heading' of the start line (default in dyno.lua)
    [string]$DynoScan,   # 'x,y,z;x,y,z;...': the first car is dropped at each point first and dyno.lua logs
                         # how many wheels are off road there ("dyno scan ..."), to find sand or dirt
    [string]$DynoKeep,  # lane keeper mode per run, e.g. 'none,pulse:5' (dyno.lua keepLane)
    [string]$DynoKeys,   # key steps per run instead of throttle/brake: 'Up:5,Up+Right:0.5,Down:5;...'
                         # (runs separated by ';', cycling; keys Up Down Left Right Space Shift W A S D)
    [string]$MenuKeys,   # menu taps after -MenuTrigger shows in Driver.log: 'Enter:2,Right:1.5,...' (key:wait s)
    [string]$MenuTrigger = 'garage\.enterGarage: true',
    [int]$MenuRounds = 1, # -MenuKeys runs this many times, each on a new -MenuTrigger line. Key 'Reload' in it (after
                         # the taps that quit to the main menu) waits for the world to go, then presses Enter until
                         # the Story world is back, as at the start (menu round trips, issue #574)
    [int]$TapMs = 120,   # how long a menu or Enter tap holds its key; a game at a few frames a second (a busy host) misses a short one
    [string]$QuitKeys,   # with Reload in -MenuKeys: keys from driving to the main menu ('Esc:5,Down:1.5,...'), tapped while
                         # the world is still up 20 s into Reload, and again every 30 s (six tries at most)
    [switch]$OnHost,
    [switch]$CopyRepoFiles, # copy files from -RepoDir into the run folder instead of linking them (the VM's C:\Repo is a
                         # VMware shared folder; tools\wsb\run-series.ps1 -Vm)
    [int]$MemorySeconds = 5, # memory.csv sample interval (0: none); peaks go into result.json "memory"
    [switch]$SpoolTrace, # also log vehicle pools and shared spool read buffer to spool.log
    [int]$StallSeconds = 120, # Story stage: give up once Driver.exe's private bytes have made no new high (+4 MB) for this
                         # long (a hung load); a slow load that still grows is waited for
    [int]$StorySeconds = 900, # Story stage: give up after this long in any case
    [int]$PauseQuietSeconds = 20, # -Probe: after the go, this long without a probe line means the world is paused: Esc
                         # (Resume-PausedWorld; the probe logs every ~2 s in wait_level at 60 fps)
    [string]$GameRootFrom, # folder whose files replace the game folder's root files of the same name (run-series.ps1 -Vm:
                         # the host game folder's current dsf_enhanced.asi and .ini); -Override wins. result.json
                         # "dsfEnhanced" records the .asi and .ini used, "gameRoot" the game folder's root file hashes.
    [string]$SaveIn,     # -Vm only: guest folder whose savegames files replace Documents\...\reloaded\savegames before
                         # launching Driver.exe (autosave.dat + optional side file; run-series.ps1 -Vm -SaveIn)
    [switch]$CopySave,   # copy Documents\...\reloaded\savegames into <RunDir>\save after Driver.exe exits (also on with -Asi or -SaveIn)
    [string]$GameDir = 'C:\Game',
    [string]$RepoDir = 'C:\Repo',
    [string]$OutputDir = 'C:\Output',
    [string]$RunPath = 'C:\Run'
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'guest-game.ps1')   # what of the game folder a guest run uses

if (-not $RunDir) { $RunDir = "$OutputDir\runs\$(Get-Date -Format 'yyyyMMdd-HHmmss')" }
New-Item -ItemType Directory -Force -Path $RunDir | Out-Null
$started = Get-Date
$events = [System.Collections.Generic.List[object]]::new()
function Note([string]$message) {
    $now = Get-Date   # wall: the guest clock, as in dsfcars.log (src/dsfforza/harness/emblem_check.py)
    $events.Add([pscustomobject]@{ t = [math]::Round(($now - $started).TotalSeconds, 1); wall = $now.ToString('HH:mm:ss.fff'); message = $message })
    $events | ConvertTo-Json | Set-Content (Join-Path $RunDir 'events.json')
}

# Memory sampler (a background runspace): every -MemorySeconds one memory.csv row with the
# machine's available and committed memory, hard page faults (pages read from disk per second:
# paging stalls), the GPU adapter's dedicated and shared use, and Driver.exe's private bytes,
# working set and address space with their peaks. WMI classes, so nothing depends on the
# Windows display language. The peaks go into result.json ("memory").
$memory = [hashtable]::Synchronized(@{ stop = $false })
$memoryJob = $null
if ($MemorySeconds -gt 0) {
    $memoryJob = [powershell]::Create()
    [void]$memoryJob.AddScript({
        param($csv, $seconds, $state, $started, $spoolScript)
        $mb = { param($bytes) [math]::Round([double]$bytes / 1MB) }
        $state.totalMB = & $mb (Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory
        $state.minAvailableMB = [double]::MaxValue
        foreach ($k in 'maxCommitMB', 'maxPagesInPerSec', 'maxGpuDedicatedMB', 'maxGpuSharedMB', 'driverPeakPrivateMB',
            'driverPeakWorkingSetMB', 'driverMaxVirtualMB', 'driverMaxGpuDedicatedMB', 'driverMaxGpuSharedMB', 'samples') { $state[$k] = 0 }
        'seconds,availableMB,commitMB,cacheMB,pagesInPerSec,gpuDedicatedMB,gpuSharedMB,driverPrivateMB,driverWorkingSetMB,driverVirtualMB,driverPeakPrivateMB,driverPeakWorkingSetMB,driverGpuDedicatedMB,driverGpuSharedMB' |
            Set-Content $csv
        $lastPages = $null
        while (-not $state.stop) {
            $row = [ordered]@{ seconds = [math]::Round(((Get-Date) - $started).TotalSeconds, 1) }
            try {
                $m = Get-CimInstance Win32_PerfRawData_PerfOS_Memory
                $row.availableMB = & $mb $m.AvailableBytes; $row.commitMB = & $mb $m.CommittedBytes; $row.cacheMB = & $mb $m.CacheBytes
                $now = [pscustomobject]@{ pages = [double]$m.PagesInputPersec; t = Get-Date }
                $row.pagesInPerSec = if ($lastPages) { [math]::Round(($now.pages - $lastPages.pages) / [math]::Max(0.1, ($now.t - $lastPages.t).TotalSeconds)) } else { 0 }
                $lastPages = $now
                $gpu = @(Get-CimInstance Win32_PerfRawData_GPUPerformanceCounters_GPUAdapterMemory -ErrorAction SilentlyContinue)
                $row.gpuDedicatedMB = & $mb ($gpu | Measure-Object DedicatedUsage -Sum).Sum
                $row.gpuSharedMB = & $mb ($gpu | Measure-Object SharedUsage -Sum).Sum
                $driver = Get-Process Driver -ErrorAction SilentlyContinue | Select-Object -First 1
                if ($driver) {
                    $row.driverPrivateMB = & $mb $driver.PrivateMemorySize64; $row.driverWorkingSetMB = & $mb $driver.WorkingSet64
                    $row.driverVirtualMB = & $mb $driver.VirtualMemorySize64
                    $row.driverPeakPrivateMB = & $mb $driver.PeakPagedMemorySize64   # PeakPagefileUsage: peak private bytes
                    $row.driverPeakWorkingSetMB = & $mb $driver.PeakWorkingSet64
                    $own = @(Get-CimInstance Win32_PerfRawData_GPUPerformanceCounters_GPUProcessMemory -ErrorAction SilentlyContinue |
                        Where-Object Name -like "pid_$($driver.Id)_*")
                    $row.driverGpuDedicatedMB = & $mb ($own | Measure-Object DedicatedUsage -Sum).Sum
                    $row.driverGpuSharedMB = & $mb ($own | Measure-Object SharedUsage -Sum).Sum
                    if ($spoolScript) {
                        $trace = Join-Path (Split-Path $csv) 'spool.log'
                        try { & $spoolScript | Add-Content $trace }
                        catch { Add-Content $trace $_.Exception.Message }
                    }
                }
                $state.samples++
                $state.minAvailableMB = [math]::Min($state.minAvailableMB, $row.availableMB)
                foreach ($pair in @(@('maxCommitMB', 'commitMB'), @('maxPagesInPerSec', 'pagesInPerSec'), @('maxGpuDedicatedMB', 'gpuDedicatedMB'),
                    @('maxGpuSharedMB', 'gpuSharedMB'), @('driverPeakPrivateMB', 'driverPeakPrivateMB'), @('driverPeakWorkingSetMB', 'driverPeakWorkingSetMB'),
                    @('driverMaxVirtualMB', 'driverVirtualMB'), @('driverMaxGpuDedicatedMB', 'driverGpuDedicatedMB'), @('driverMaxGpuSharedMB', 'driverGpuSharedMB'))) {
                    if ($null -ne $row[$pair[1]]) { $state[$pair[0]] = [math]::Max($state[$pair[0]], $row[$pair[1]]) }
                }
                $state.last = $row.seconds
            } catch { $state.error = $_.Exception.Message }
            Add-Content $csv (($row.Values | ForEach-Object { "$_" -replace ',', '.' }) -join ',')
            for ($i = 0; $i -lt $seconds * 4 -and -not $state.stop; $i++) { Start-Sleep -Milliseconds 250 }
        }
    }).AddArgument((Join-Path $RunDir 'memory.csv')).AddArgument($MemorySeconds).AddArgument($memory).AddArgument($started)
    $spoolScript = if ($SpoolTrace) { Join-Path $RepoDir 'tools\game\dump-spool-limits.ps1' }
    [void]$memoryJob.AddArgument($spoolScript)
    $memoryHandle = $memoryJob.BeginInvoke()
}
function Stop-MemorySampler {
    if (-not $memoryJob) { return $null }
    $memory.stop = $true
    try { [void]$memoryJob.EndInvoke($memoryHandle) } catch { $memory.error = $_.Exception.Message }
    $memoryJob.Dispose(); $script:memoryJob = $null
    $summary = [ordered]@{}
    foreach ($k in 'totalMB', 'minAvailableMB', 'maxCommitMB', 'maxPagesInPerSec', 'maxGpuDedicatedMB', 'maxGpuSharedMB', 'driverPeakPrivateMB',
        'driverPeakWorkingSetMB', 'driverMaxVirtualMB', 'driverMaxGpuDedicatedMB', 'driverMaxGpuSharedMB', 'samples', 'error') {
        if ($null -ne $memory[$k]) { $summary[$k] = $memory[$k] }
    }
    if ($summary.totalMB -and $summary.minAvailableMB -lt [double]::MaxValue) { $summary.peakUsedMB = $summary.totalMB - $summary.minAvailableMB }
    else { $summary.Remove('minAvailableMB') }
    return $summary
}

Add-Type -AssemblyName System.Drawing, System.Windows.Forms
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class DsfGuest {
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] public static extern bool WritePrivateProfileString(string section, string key, string value, string path);
    [DllImport("kernel32.dll", SetLastError = true)] public static extern IntPtr OpenProcess(uint access, bool inherit, uint pid);
    [DllImport("kernel32.dll", SetLastError = true)] public static extern bool ReadProcessMemory(IntPtr p, IntPtr a, byte[] b, UIntPtr s, out UIntPtr r);
    [DllImport("kernel32.dll")] public static extern bool CloseHandle(IntPtr h);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr w, out uint pid);
    [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint a, uint b, bool v);
    [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr w);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr w);
    [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr FindWindow(string cls, string title);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr w, uint msg, IntPtr wp, IntPtr lp);
    [StructLayout(LayoutKind.Sequential)] public struct Rect { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr w, out Rect r);

    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr w, IntPtr after, int x, int y, int cx, int cy, uint flags);
    [DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint flags);
    public static int Skipped;
    // On the host: when an elevated window (which no API call can take the foreground from)
    // is in front, click the game window's corner to activate it, if the game is what's there.
    public static bool ClickToActivate;
    public static int TapMs = 120;
    public static string LastClick = "";
    [StructLayout(LayoutKind.Sequential)] public struct Point { public int X, Y; }
    [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(Point p);
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint flags, int x, int y, uint data, UIntPtr extra);

    public static uint ReadU32(IntPtr p, long address) {
        var buffer = new byte[4]; UIntPtr read;
        if (!ReadProcessMemory(p, new IntPtr(address), buffer, new UIntPtr(4), out read) || read.ToUInt64() != 4) return 0;
        return BitConverter.ToUInt32(buffer, 0);
    }

    // Foreground the window inside the guest desktop and tap a key. Arrow keys
    // need extended = true for DirectInput to see the right scan code.
    public static void Tap(IntPtr window, byte vk, byte scan) { Tap(window, vk, scan, false); }
    public static void Tap(IntPtr window, byte vk, byte scan, bool extended) { Send(window, vk, scan, extended, 3); }
    // Hold or release a key; Hold again to keep the game in the foreground.
    public static void Hold(IntPtr window, byte vk, byte scan, bool extended) { Send(window, vk, scan, extended, 1); }
    public static void Release(IntPtr window, byte vk, byte scan, bool extended) { Send(window, vk, scan, extended, 2); }
    // what: 1 key down, 2 key up, 3 both (a tap).
    static void Send(IntPtr window, byte vk, byte scan, bool extended, int what) {
        uint ext = extended ? 1u : 0u;
        uint pid;
        uint fg = GetWindowThreadProcessId(GetForegroundWindow(), out pid);
        uint target = GetWindowThreadProcessId(window, out pid);
        uint self = GetCurrentThreadId();
        if (fg != 0) AttachThreadInput(self, fg, true);
        if (target != 0 && target != fg) AttachThreadInput(self, target, true);
        try {
            BringWindowToTop(window); SetForegroundWindow(window);
            System.Threading.Thread.Sleep(150);
            // Never type into another window (on the host: the user's apps). Key-ups are harmless.
            uint fgPid, gamePid;
            GetWindowThreadProcessId(GetForegroundWindow(), out fgPid);
            GetWindowThreadProcessId(window, out gamePid);
            if ((what & 1) != 0 && window != IntPtr.Zero && fgPid != gamePid && ClickToActivate) {
                Rect r; GetWindowRect(window, out r);
                var corner = new Point { X = r.Left + 6, Y = r.Top + 6 };
                uint underPid; GetWindowThreadProcessId(WindowFromPoint(corner), out underPid);
                LastClick = "rect " + r.Left + "," + r.Top + "," + r.Right + "," + r.Bottom + " under pid " + underPid + " game pid " + gamePid + " fg pid " + fgPid;
                if (underPid == gamePid) {
                    SetCursorPos(corner.X, corner.Y);
                    mouse_event(2, 0, 0, 0, UIntPtr.Zero); System.Threading.Thread.Sleep(60); mouse_event(4, 0, 0, 0, UIntPtr.Zero);
                    System.Threading.Thread.Sleep(300);
                    GetWindowThreadProcessId(GetForegroundWindow(), out fgPid);
                }
            }
            if ((what & 1) != 0 && (window == IntPtr.Zero || fgPid != gamePid)) { Skipped++; return; }
            if ((what & 1) != 0) keybd_event(vk, scan, ext, UIntPtr.Zero);
            if (what == 3) System.Threading.Thread.Sleep(TapMs);
            if ((what & 2) != 0) keybd_event(vk, scan, ext | 2u, UIntPtr.Zero);
        } finally {
            if (target != 0 && target != fg) AttachThreadInput(self, target, false);
            if (fg != 0) AttachThreadInput(self, fg, false);
        }
    }
}
'@

function Remove-RunTree([string]$Path) {
    # Delete links without following them into the read-only game folder.
    if (-not (Test-Path -LiteralPath $Path)) { return }
    foreach ($item in Get-ChildItem -LiteralPath $Path -Force) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            if ($item.PSIsContainer) { [IO.Directory]::Delete($item.FullName) } else { [IO.File]::Delete($item.FullName) }
        }
        elseif ($item.PSIsContainer) { Remove-RunTree $item.FullName; [IO.Directory]::Delete($item.FullName) }
        else { [IO.File]::SetAttributes($item.FullName, 'Normal'); [IO.File]::Delete($item.FullName) }
    }
}

function Clear-ReadOnly([string]$Path) {
    # Copies from a read-only source (the VM's C:\Repo shared folder) keep the ReadOnly flag;
    # the harness rewrites some of them (lightsync.lua). Links are not followed.
    foreach ($item in Get-ChildItem -LiteralPath $Path -Force) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
        if ($item.PSIsContainer) { Clear-ReadOnly $item.FullName }
        elseif ($item.IsReadOnly) { $item.IsReadOnly = $false }
    }
}

# On the host the game goes to a secondary monitor when there is one: a protected
# Windows Firewall prompt for the run copy of Driver.exe can sit over the middle of
# the primary one, and nothing without admin rights can close it.
$targetScreen = if ($OnHost) { [System.Windows.Forms.Screen]::AllScreens | Where-Object { -not $_.Primary } | Select-Object -First 1 }
# With one monitor, the game goes to its top-left corner, clear of the centred prompt
# (else the prompt covers the chase car in every shot).
if ($OnHost -and -not $targetScreen) { $targetScreen = [System.Windows.Forms.Screen]::PrimaryScreen }

function Get-GameWindow {
    # The handle changes when dsf_enhanced makes the window borderless.
    $driver.Refresh()
    $window = $driver.MainWindowHandle
    if ($targetScreen -and $window -ne [IntPtr]::Zero) {
        $rect = New-Object DsfGuest+Rect
        [DsfGuest]::GetWindowRect($window, [ref]$rect) | Out-Null
        $b = $targetScreen.Bounds
        if ($rect.Left -lt $b.Left -or $rect.Top -lt $b.Top -or $rect.Left -ge $b.Right -or $rect.Top -ge $b.Bottom -or
            $window -ne $script:placedWindow) {
            # Topmost (other windows on that monitor would cover it), SWP_NOSIZE | SWP_NOACTIVATE.
            [DsfGuest]::SetWindowPos($window, [IntPtr](-1), $b.Left, $b.Top, 0, 0, 0x11) | Out-Null
            $script:placedWindow = $window
        }
    }
    return $window
}

function Test-CrashDialog {
    # DriverNGHook shows this dialog on a fatal error and writes its minidump
    # only after OK is pressed. Press it, wait for the dump, report the crash.
    $dialog = [DsfGuest]::FindWindow('#32770', 'Driver San Francisco | DriverNGHook')
    if ($dialog -eq [IntPtr]::Zero) { return $false }
    Save-Shot 'crash-dialog.png'
    [DsfGuest]::PostMessage($dialog, 0x0111, [IntPtr]1, [IntPtr]::Zero) | Out-Null  # WM_COMMAND IDOK
    for ($i = 0; $i -lt 60 -and -not (Get-ChildItem $RunPath -Filter *.dmp | Where-Object LastWriteTime -gt $started); $i++) {
        Start-Sleep -Milliseconds 500
    }
    Start-Sleep -Seconds 3  # let the writer finish
    return $true
}

# Shot captions: once the probe's observe stage starts, each screenshot (not the menu-NN.png menu
# shots) gets a strip of $captionPx rows below the frame, so the game's pixels stay where they
# were: the shot's name, the car the player is in (spool ID and name), the probe's view and the
# archive. The car and view come from clonetest.lua's latest "shot <n>: id=.. view=.." line in
# Driver.log, read just before and just after the frame is copied (DriverNGHook closes the log after
# every line); result.json "shots" has every caption, "shotCaptionPx" the strip's height.
$captionPx = 22
$script:captionShots = $false
$script:shotCaptions = [ordered]@{}
$carNames = @{}   # spool ID -> name for captions (Set-CarNames)
$captionFont = New-Object System.Drawing.Font('Consolas', 13, [System.Drawing.FontStyle]::Regular, [System.Drawing.GraphicsUnit]::Pixel)

function Set-CarNames([string]$PortedLua) {
    # Vanilla: research\hosts.tsv's model, else vehicles.tsv's first. Ported: the build's dngvehicles.lua
    # (ported.lua) entries '[id] = { host = N, media = "...", name = "..." ...'.
    foreach ($tsv in 'vehicles.tsv', 'hosts.tsv') {
        $path = Join-Path $RepoDir "research\$tsv"
        if (-not (Test-Path -LiteralPath $path)) { continue }
        $rows = @(Import-Csv -LiteralPath $path -Delimiter "`t")
        foreach ($row in $rows) {
            $id = if ($tsv -eq 'hosts.tsv') { $row.id } else { $row.spool_id }
            if ($id -match '^\d+$' -and $row.model) { $carNames[[int]$id] = "$(($row.model -split '\|')[0]) (vanilla)" }
        }
    }
    if ($PortedLua -and (Test-Path -LiteralPath $PortedLua)) {
        foreach ($m in [regex]::Matches((Get-Content -LiteralPath $PortedLua -Raw), '\[(\d+)\] = \{ host = (\d+), media = "([^"]*)", name = "([^"]*)"')) {
            $carNames[[int]$m.Groups[1].Value] = "$($m.Groups[4].Value) [$($m.Groups[3].Value)] (ported, host $($m.Groups[2].Value))"
        }
    }
}

$script:shotLogPos = 0
$script:shotState = @{}
function Read-ShotState {
    # The probe's latest shot line, reading on from where the last call stopped.
    try {
        $stream = [IO.File]::Open((Join-Path $RunPath 'Driver.log'), 'Open', 'Read', 'ReadWrite')
        try {
            if ($stream.Length -lt $script:shotLogPos) { $script:shotLogPos = 0 }
            [void]$stream.Seek($script:shotLogPos, 'Begin')
            $bytes = New-Object byte[] ($stream.Length - $script:shotLogPos)
            $read = $stream.Read($bytes, 0, $bytes.Length)
        } finally { $stream.Dispose() }
        $cut = if ($read -gt 0) { [Array]::LastIndexOf($bytes, [byte]10, $read - 1) } else { -1 }
        if ($cut -ge 0) {
            $script:shotLogPos += $cut + 1
            $last = [regex]::Matches([Text.Encoding]::UTF8.GetString($bytes, 0, $cut + 1), '\[dsfforza\] shot (\d+): ([^\r\n]*)') |
                Select-Object -Last 1
            if ($last) {
                $state = @{ seq = $last.Groups[1].Value }
                foreach ($pair in ($last.Groups[2].Value -split ' ')) { $k, $v = $pair -split '=', 2; if ($k) { $state[$k] = $v } }
                $script:shotState = $state
            }
        }
    } catch { }
    return $script:shotState
}

function Get-CarText([string]$id) {
    if ($id -notmatch '^\d+$') { return $null }
    $name = $carNames[[int]$id]
    return "ID $id $(if ($name) { $name } else { '(no name)' })"
}

function Get-ShotCaption([string]$Name, $before, $after) {
    $parts = @([IO.Path]::GetFileNameWithoutExtension($Name))
    if ($after.seq) {
        $car = Get-CarText $after.id
        $parts += $(if ($car) { $car } elseif ($after.probe) { "no car (probe ID $($after.probe) next)" } else { 'no car' })
        $parts += "view $($after.view)"
        if ($before.seq -and $before.seq -ne $after.seq) {
            $parts += "changed during the shot (was $(if ($before.id) { "ID $($before.id)" } else { 'no car' }), view $($before.view))"
        }
    }
    else {
        # No shot state (a probe from before it): the probe's latest "id N:" line, which lags.
        $line = if (Test-Path $log) { Select-String -LiteralPath $log -Pattern '\[dsfforza\] id (\d+): ' | Select-Object -Last 1 }
        $parts += $(if ($line) { "$(Get-CarText $line.Matches[0].Groups[1].Value) (from Driver.log, may lag)" } else { 'car unknown' })
    }
    $parts += $ShotLabel
    return $parts -join '  |  '
}

function Save-Shot([string]$Name) {
    try {
        $window = Get-GameWindow
        $rect = New-Object DsfGuest+Rect
        [DsfGuest]::GetWindowRect($window, [ref]$rect) | Out-Null
        # Clip to the guest screen; the borderless window can be larger.
        $screen = [System.Windows.Forms.Screen]::FromHandle($window).Bounds
        $left = [math]::Max($rect.Left, $screen.Left); $top = [math]::Max($rect.Top, $screen.Top)
        $w = [math]::Min($rect.Right, $screen.Right) - $left; $h = [math]::Min($rect.Bottom, $screen.Bottom) - $top
        if ($w -le 0 -or $h -le 0) { Note "screenshot $Name skipped: window $window rect $($rect.Left),$($rect.Top),$($rect.Right),$($rect.Bottom)"; return }
        $rect.Left = $left; $rect.Top = $top
        $caption = $script:captionShots -and $Name -notlike 'menu-*'
        if ($caption) { $before = Read-ShotState }
        $bitmap = New-Object System.Drawing.Bitmap $w, ($h + $(if ($caption) { $captionPx } else { 0 }))
        $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
        $graphics.CopyFromScreen($rect.Left, $rect.Top, 0, 0, (New-Object System.Drawing.Size $w, $h))
        if ($caption) {
            $text = Get-ShotCaption $Name $before (Read-ShotState)
            $script:shotCaptions[$Name] = $text
            $graphics.FillRectangle([System.Drawing.Brushes]::Black, 0, $h, $w, $captionPx)
            $graphics.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit
            $format = New-Object System.Drawing.StringFormat
            $format.Trimming = [System.Drawing.StringTrimming]::EllipsisCharacter
            $format.FormatFlags = [System.Drawing.StringFormatFlags]::NoWrap
            $format.LineAlignment = [System.Drawing.StringAlignment]::Center
            $graphics.DrawString($text, $captionFont, [System.Drawing.Brushes]::White,
                (New-Object System.Drawing.RectangleF 6, $h, ($w - 12), $captionPx), $format)
            $format.Dispose()
        }
        $bitmap.Save((Join-Path $RunDir $Name), [System.Drawing.Imaging.ImageFormat]::Png)
        $graphics.Dispose(); $bitmap.Dispose()
    }
    catch { Note "screenshot $Name failed: $($_.Exception.Message)" }
}

[DsfGuest]::SetProcessDPIAware() | Out-Null   # screen coordinates in real pixels
[DsfGuest]::ClickToActivate = [bool]$OnHost
[DsfGuest]::TapMs = $TapMs
# On the host: keep the display on (screenshots) while this run lasts.
if ($OnHost) { [DsfGuest]::SetThreadExecutionState([uint32]2147483651) | Out-Null }

$result = [ordered]@{ archive = $Archive; hook = [bool]$Hook; probe = [bool]$Probe; stage = 'start' }
if (-not $ShotLabel) { $ShotLabel = $Archive -replace "^$([regex]::Escape($RepoDir))\\", '' }
try {
    # First events.json line before anything is stopped or removed: run-series.ps1 -Vm takes an
    # events.json as "the guest's run started" and then never starts a second one in this folder.
    Note 'run-test started'
    Get-Process Driver -ErrorAction SilentlyContinue | Stop-Process -Force
    Start-Sleep -Milliseconds 500

    # Build the run folder (C:\Run in the sandbox).
    $run = $RunPath
    Remove-RunTree $run
    New-Item -ItemType Directory -Force -Path $run | Out-Null
    $result.gameRoot = [ordered]@{}   # SHA-256 of the game folder's root files (run-series.ps1 -Vm compares the host's)
    # In a guest (VM or sandbox) only the files guest-game.ps1 lets through: the sandbox reads the host
    # folder itself, and a VM's C:\Game from before that list can still hold DXVK's d3d9.dll.
    $skippedRoot = @()
    foreach ($file in Get-ChildItem $GameDir -File | Where-Object { $_.Extension -notin '.log', '.dmp' }) {
        if (-not $OnHost -and -not (Test-GuestGameFile $file.Name)) { $skippedRoot += $file.Name; continue }
        Copy-Item -LiteralPath $file.FullName -Destination $run
        $result.gameRoot[$file.Name] = (Get-FileHash -LiteralPath $file.FullName).Hash
    }
    if ($skippedRoot) { $result.gameRootSkipped = $skippedRoot; Note "root files left out (guest-game.ps1): $($skippedRoot -join ', ')" }
    # -GameRootFrom: its files replace the game folder's root files of the same name (run-series.ps1
    # -Vm: the host game folder's current dsf_enhanced.asi and .ini; C:\Game in the VM is a copy
    # from when it was provisioned). -Override still wins (below).
    $rootFrom = @{}
    if ($GameRootFrom) {
        foreach ($file in Get-ChildItem -LiteralPath $GameRootFrom -File) {
            Copy-Item -LiteralPath $file.FullName (Join-Path $run $file.Name) -Force
            $rootFrom[$file.Name.ToLower()] = $file.FullName
        }
        Note "root files from ${GameRootFrom}: $(($rootFrom.Keys | Sort-Object) -join ', ')"
    }
    if (-not $OnHost) { Copy-Item "$OutputDir\HostDll\*.dll" $run }
    $iniFrom = if ($rootFrom['dsf_enhanced.ini']) { $rootFrom['dsf_enhanced.ini'] } else { Join-Path $GameDir 'dsf_enhanced.ini' }
    # The run copy: game LOD and traffic distance scales at 1.0; in a guest DLSS 5 and DLAA off (guest-game.ps1).
    Get-RunEnhancedIni (Get-Content -LiteralPath $iniFrom) -Guest:(-not $OnHost) | Set-Content (Join-Path $run 'dsf_enhanced.ini')
    Remove-Item (Join-Path $run 'Driver.log'), (Join-Path $run 'dsf_enhanced.log') -ErrorAction SilentlyContinue

    # -Override: relative game path (lower-case) -> replacement file.
    $overrides = @{}
    foreach ($pair in ($Override -split ';' | Where-Object { $_ })) {
        $name, $path = $pair -split '=', 2
        $overrides[$name.Trim().ToLower()] = $path.Trim()
    }
    # A key without a folder names a root file (e.g. 'dsf_enhanced.asi=out\x\dsf_enhanced.asi',
    # 'dsf_enhanced.ini=out\x\test.ini'): copied over the run folder's copy, so a test plugin
    # never touches the game folder. An overridden dsf_enhanced.ini is used as given (no rewrite above).
    foreach ($key in @($overrides.Keys | Where-Object { $_ -notmatch '\\' })) {
        Copy-Item $overrides[$key] (Join-Path $run $key) -Force
        Note "root file $key <- $($overrides[$key])"
    }
    # Which dsf_enhanced the run uses: the .asi's hash and source, the source .ini's hash (the
    # run copy has TrafficSpawnDistanceScale and LODEngineThresholdScale set to 1.0, and in a guest
    # DLSS 5 and DLAA off, unless overridden).
    $sourceOf = { param($name) if ($overrides[$name]) { $overrides[$name] } elseif ($rootFrom[$name]) { $rootFrom[$name] } else { Join-Path $GameDir $name } }
    $hashOf = { param($path) if (Test-Path -LiteralPath $path) { (Get-FileHash -LiteralPath $path).Hash } }
    $iniSource = & $sourceOf 'dsf_enhanced.ini'
    $result.dsfEnhanced = [ordered]@{
        asi = & $hashOf (Join-Path $run 'dsf_enhanced.asi'); asiFrom = & $sourceOf 'dsf_enhanced.asi'
        ini = & $hashOf $iniSource; iniFrom = $iniSource; iniRewritten = -not $overrides['dsf_enhanced.ini'] }
    # Never expose a large vehicle directly to the stock reader. Stage v4 in
    # the private plugins folder only, leaving the vanilla archive available.
    $stream = [IO.File]::OpenRead($Archive)
    try {
        $header = New-Object byte[] 16
        $extended = $stream.Read($header, 0, 16) -eq 16 -and
            [Text.Encoding]::ASCII.GetString($header, 0, 4) -eq 'CHNK' -and [BitConverter]::ToUInt32($header, 12) -eq 4
    } finally { $stream.Dispose() }
    if ($extended) {
        if (-not $Asi -or (Split-Path $Asi -Leaf) -ne 'dsfcars.asi' -or
            -not [Text.Encoding]::ASCII.GetString([IO.File]::ReadAllBytes($Asi)).Contains('archive.vehicle_buffer_v1')) {
            throw 'CHNK v4 needs -Asi with archive.vehicle_buffer_v1'
        }
        $overrides['install\dngvehicles.sp'] = Join-Path $RepoDir 'out\vanilla\Install\dngvehicles.sp'
    } else {
        $overrides['install\dngvehicles.sp'] = $Archive
    }
    # The build's files: an archive named dngvehicles.sp in a port_batch build folder goes with
    # the files tools\install.ps1 installs beside it: dngvehicles.lua as dsfcars\ported.lua
    # (register.lua makes each car's vehicleStats entry from it) and gui\ (gui.sp, Fonts.fchunk,
    # hud.lua and Locale\<language>\global.fchunk: the car's own badge, plate and pictures).
    # Without an entry the HUD draws a row of other cars' badges and plates over the screen
    # (research/in-game-tests.md, "The HUD needs a vehicleStats entry"). -Override and -LuaFiles
    # win; -ArchiveOnly takes none. register.lua doesn't add these cars to traffic here, as before.
    $buildLua = [ordered]@{}   # UserLuaScripts name -> file, copied before -LuaFiles
    $buildFiles = @()
    $buildFolder = Split-Path $Archive
    if (-not $ArchiveOnly -and (Split-Path $Archive -Leaf) -eq 'dngvehicles.sp' -and
        (Test-Path -LiteralPath (Join-Path $buildFolder 'dngvehicles.lua'))) {
        $buildLua['dsfcars\ported.lua'] = Join-Path $buildFolder 'dngvehicles.lua'
        $gui = Join-Path $buildFolder 'gui'
        if (@('gui.sp', 'Fonts.fchunk', 'hud.lua' | Where-Object { Test-Path -LiteralPath (Join-Path $gui $_) }).Count -eq 3) {
            $buildLua['dsfcars\hud.lua'] = Join-Path $gui 'hud.lua'
            $guiFiles = @{ 'install\gui.sp' = Join-Path $gui 'gui.sp'; 'media\fonts.fchunk' = Join-Path $gui 'Fonts.fchunk' }
            foreach ($file in Get-ChildItem -LiteralPath (Join-Path $gui 'Locale') -Recurse -File -Filter 'global.fchunk' -ErrorAction SilentlyContinue) {
                $guiFiles["locale\$($file.Directory.Name.ToLower())\global.fchunk"] = $file.FullName
            }
            foreach ($key in $guiFiles.Keys) {
                if (-not $overrides.ContainsKey($key)) { $overrides[$key] = $guiFiles[$key]; $buildFiles += $guiFiles[$key] }
            }
        }
        foreach ($pair in ($LuaFiles -split ';' | Where-Object { $_ })) { $buildLua.Remove(($pair -split '=', 2)[0].Trim()) }
        $buildFiles += @($buildLua.Values)
        Note "build files from ${buildFolder}: $(($buildFiles | ForEach-Object { $_.Substring($buildFolder.Length + 1) }) -join ', ')"
    }
    $result.buildFiles = $buildFiles
    # Car names for the shot captions: the ported.lua the probe gets (-LuaFiles, else the build's
    # dngvehicles.lua beside the archive, -ArchiveOnly too: its IDs are the archive's cars).
    $portedLua = Join-Path $buildFolder 'dngvehicles.lua'
    foreach ($pair in ($LuaFiles -split ';' | Where-Object { $_ })) {
        $name, $path = $pair -split '=', 2
        if ($name.Trim() -eq 'dsfcars\ported.lua') { $portedLua = $path.Trim() }
    }
    if ($Probe) { Set-CarNames $(if ((Split-Path $Archive -Leaf) -eq 'dngvehicles.sp' -or $LuaFiles -match 'ported\.lua') { $portedLua }) }
    # A dsfforza install on the host (tools\install.ps1) replaces some game files. Tests use
    # the repo's copy of the originals (out\vanilla, see src\dsfforza\game\game_paths.py) unless -Override
    # names a file. Never link the install's own dsfcars-backup: a running test would hold
    # those files open and block install.ps1.
    $backup = Join-Path $RepoDir 'out\vanilla'
    $installed = (Test-Path (Join-Path $GameDir 'dsfcars-backup')) -or (Test-Path (Join-Path $GameDir 'dsfforza-backup'))   # (its name before the rename)
    if ($installed -and (Test-Path $backup)) {
        foreach ($file in Get-ChildItem $backup -Recurse -File | Where-Object { $_.Name -ne 'install.json' }) {
            $key = $file.FullName.Substring($backup.Length + 1).ToLower()
            if ($key -like 'common\*') { continue }   # UserLuaScripts come from the repo
            if (-not $overrides.ContainsKey($key)) { $overrides[$key] = $file.FullName }
        }
    }

    # A file link: a symlink, else (no symlink privilege on the host) a hard link on the
    # same volume, else a copy.
    function New-FileLink([string]$path, [string]$from) {
        if ($CopyRepoFiles -and $from.StartsWith("$RepoDir\", [StringComparison]::OrdinalIgnoreCase)) { Copy-Item $from $path; return }
        try { New-Item -ItemType SymbolicLink -Path $path -Target $from -ErrorAction Stop | Out-Null; return } catch { }
        if ([IO.Path]::GetPathRoot((Resolve-Path $from).Path) -eq [IO.Path]::GetPathRoot($path)) {
            try { New-Item -ItemType HardLink -Path $path -Target $from -ErrorAction Stop | Out-Null; return } catch { }
        }
        Copy-Item $from $path
    }

    # A folder with no overridden file below it becomes one junction; otherwise a real folder of
    # file links (overridden ones to their replacement) and, recursively, the same for subfolders.
    function Add-LinkTree([string]$source, [string]$target, [string]$key) {
        if (-not @($overrides.Keys | Where-Object { $_.StartsWith($key + '\') }).Count) {
            New-Item -ItemType Junction -Path $target -Target $source | Out-Null
            return
        }
        New-Item -ItemType Directory -Path $target | Out-Null
        foreach ($item in Get-ChildItem $source) {
            $itemKey = "$key\$($item.Name.ToLower())"
            if ($item.PSIsContainer) {
                Add-LinkTree $item.FullName (Join-Path $target $item.Name) $itemKey
            } else {
                $from = if ($overrides.ContainsKey($itemKey)) { $overrides[$itemKey] } else { $item.FullName }
                New-FileLink (Join-Path $target $item.Name) $from
            }
        }
    }

    $overlayHook = $Overlay -and (Test-Path -LiteralPath (Join-Path $Overlay 'plugins\DriverNGHook.asi'))
    $skippedDirs = @()
    foreach ($dir in Get-ChildItem $GameDir -Directory) {
        # In a guest, the retail game's folders and plugins only (guest-game.ps1).
        if (-not $OnHost -and -not (Test-GuestGameFolder $dir.Name)) { $skippedDirs += $dir.Name; continue }
        $target = Join-Path $run $dir.Name
        switch ($dir.Name) {
            'Install' {
                New-Item -ItemType Directory -Path $target | Out-Null
                foreach ($file in Get-ChildItem $dir.FullName -File) {
                    $key = "install\$($file.Name.ToLower())"
                    $source = if ($overrides.ContainsKey($key)) { $overrides[$key] } else { $file.FullName }
                    New-FileLink (Join-Path $target $file.Name) $source
                }
            }
            'Common' {
                New-Item -ItemType Directory -Path $target | Out-Null
                foreach ($sub in Get-ChildItem $dir.FullName -Directory) {
                    if ($sub.Name -eq 'UserLuaScripts') { continue }
                    New-Item -ItemType Junction -Path (Join-Path $target $sub.Name) -Target $sub.FullName | Out-Null
                }
                $userLua = New-Item -ItemType Directory -Path (Join-Path $target 'UserLuaScripts')
                if ($Probe) {
                    Copy-Item (Join-Path $RepoDir 'tools\game\lua\*') $userLua.FullName -Recurse
                    foreach ($name in $buildLua.Keys) { Copy-Item $buildLua[$name] (Join-Path $userLua.FullName $name) -Force }
                    foreach ($pair in ($LuaFiles -split ';' | Where-Object { $_ })) {
                        $name, $path = $pair -split '=', 2
                        Copy-Item $path.Trim() (Join-Path $userLua.FullName $name.Trim()) -Force
                    }
                    $luaList = { param($text) ($text -split ',' | Where-Object { $_ } | ForEach-Object { [int]$_ }) -join ', ' }
                    $fields = @()
                    if ($ProbeIds) { $fields += "ids = { $(& $luaList $ProbeIds) }" }
                    if ($TrafficIds) { $fields += "traffic = { $(& $luaList $TrafficIds) }" }
                    if ($Traffic) { $fields += "traffic_on = true" }
                    if ($AheadIds) { $fields += "ahead = { $(& $luaList $AheadIds) }" }
                    if ($DriveSeconds) { $fields += "drive = $DriveSeconds" }
                    if ($HoldMph) { $fields += "hold_mph = { $(& $luaList $HoldMph) }" }
                    if ($Damage) { $fields += "damage = true" }
                    if ($DamagePanels) { $fields += "damage_panels = true" }
                    if ($DamageSide) { $fields += "damage_side = true" }
                    if ($GlassLadder) { $fields += "glass_ladder = true" }
                    if ($Palette -ge 0) { $fields += "palette = $Palette" }
                    if (-not $Ui -and -not $MenuKeys) { $fields += "hide_ui = true" }
                    $fields += "wait_go = true"   # the first car waits for dsfcars\go.lua (below, after the Up presses)
                    if ($buildLua.Contains('dsfcars\ported.lua')) { $fields += "register = { interesting = false }" }
                    if ($Views) { $fields += "views = { " + (($Views -split ',' | Where-Object { $_ } | ForEach-Object { "`"$($_.Trim())`"" }) -join ', ') + " }" }
                    if ($Lights) {
                        $fields += $(if ($LightsDriveOnly) { "lights = { dark = true, phases = false }" } else { "lights = { dark = true }" })
                        # Reset every run: a lightsync.lua left at an old phase (-1) would end the
                        # Lua's first car at once.
                        [IO.File]::WriteAllText((Join-Path $userLua.FullName 'dsfcars\lightsync.lua'), "return { phase = 0 }`r`n")
                    }
                    if ($Dyno) {
                        $dynoFields = "runs = $DynoRuns"
                        if ($DynoStart) { $dynoFields += ", start = { $DynoStart }" }
                        if ($DynoScan) { $dynoFields += ", scan = { " + (($DynoScan -split '[;,]' | Where-Object { $_ }) -join ', ') + " }" }
                        if ($DynoKeep) { $dynoFields += ", keep = { " + (($DynoKeep -split ',' | ForEach-Object { "`"$_`"" }) -join ', ') + " }" }
                        $fields += "dyno = { $dynoFields }"
                    }
                    if ($fields) {
                        "return { $($fields -join ', ') }" |
                            Set-Content (Join-Path $userLua.FullName 'dsfcars\config.lua') -Encoding ASCII
                    }
                }
            }
            'plugins' {
                New-Item -ItemType Directory -Path $target | Out-Null
                # install.ps1 leaves a DriverNGHook it finds alone: an -Overlay that brings its own build
                # (Felony Rework's) keeps it, and the pinned DriverNGHook stays out.
                if ($Hook -and -not $overlayHook) {
                    $hookPlugins = Join-Path $RepoDir 'out\tools-dl\dnghook-0.7.2-fix2\plugins'
                    if (-not (Test-Path (Join-Path $hookPlugins 'DriverNGHook.asi'))) {
                        throw "DriverNGHook not cached at $hookPlugins; run 'uv run dsff thirdparty fetch dnghook' (run-series.ps1 fetches it automatically)"
                    }
                    Copy-Item (Join-Path $hookPlugins '*') $target -Recurse
                }
                if ($Asi) {
                    Copy-Item $Asi $target
                    $asiIni = [IO.Path]::ChangeExtension($Asi, '.ini')
                    if (Test-Path $asiIni) { Copy-Item $asiIni $target }
                    if ($extended) {
                        New-FileLink (Join-Path $target 'vehicles.sp') $Archive
                    }
                }
            }
            'dsfcars-backup' { }
            'dsfforza-backup' { }   # (its name before the rename)
            default { Add-LinkTree $dir.FullName $target $dir.Name.ToLower() }
        }
    }
    if ($skippedDirs) { $result.gameFoldersSkipped = $skippedDirs; Note "game folders left out (guest-game.ps1): $($skippedDirs -join ', ')" }

    # -Overlay: another mod's files, as a player has them after installing that mod and then ours
    # with install.ps1 -Force (research/felony-rework.md):
    #   - the mod's files replace the game's (root files, media, Common\LuaScripts, fmv, ...);
    #   - ours win: the archive and build files, -Override, -GameRootFrom, and whatever this script
    #     put in plugins (dsfcars.asi) and Common\UserLuaScripts (the bootstrap, register.lua, ...);
    #   - with -Probe, the mod's Common\UserLuaScripts\bootstrap.lua becomes
    #     dsfcars\chained-bootstrap.lua, which the test bootstrap runs first like the player one;
    #   - its plugins\DriverNGHook.asi replaces the pinned build (above), as install.ps1 keeps a hook it finds.
    # Every file is a copy. A junction on the way into the game folder is split into a real folder
    # of links first, and a linked file is unlinked before the copy, so nothing reaches C:\Game.
    if ($Overlay) {
        $overlayRoot = (Resolve-Path -LiteralPath $Overlay).Path
        function Split-RunJunction([string]$dir) {
            $from = @((Get-Item -LiteralPath $dir -Force).Target)[0] -replace '^\\(\?\?|\\\?)\\', ''
            [IO.Directory]::Delete($dir)   # the junction only
            New-Item -ItemType Directory -Path $dir | Out-Null
            foreach ($item in Get-ChildItem -LiteralPath $from -Force) {
                $path = Join-Path $dir $item.Name
                if ($item.PSIsContainer) { New-Item -ItemType Junction -Path $path -Target $item.FullName | Out-Null }
                else { New-FileLink $path $item.FullName }
            }
        }
        function Use-RunFolder([string]$relative) {
            $path = $run
            foreach ($part in ($relative -split '\\' | Where-Object { $_ })) {
                $path = Join-Path $path $part
                $item = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
                if (-not $item) { New-Item -ItemType Directory -Path $path | Out-Null }
                elseif ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { Split-RunJunction $path }
            }
        }
        $laid = 0; $kept = @(); $chained = $null
        foreach ($file in Get-ChildItem -LiteralPath $overlayRoot -Recurse -File -Force) {
            $relative = $file.FullName.Substring($overlayRoot.Length + 1)
            if ($Probe -and $relative -eq 'Common\UserLuaScripts\bootstrap.lua') {
                $relative = 'Common\UserLuaScripts\dsfcars\chained-bootstrap.lua'
                $chained = $file.FullName
            }
            $key = $relative.ToLower()
            $dest = Join-Path $run $relative
            $ourFolder = $key -like 'common\userluascripts\*' -or $key -like 'plugins\*'
            if ($overrides.ContainsKey($key) -or $rootFrom.ContainsKey($key) -or ($ourFolder -and (Test-Path -LiteralPath $dest))) {
                $kept += $relative
                continue
            }
            $parent = Split-Path $relative
            if ($parent) { Use-RunFolder $parent }
            if (Test-Path -LiteralPath $dest) {
                # The link (or the run's copy), never its target; a read-only copy loses the flag first.
                try { [IO.File]::Delete($dest) } catch { [IO.File]::SetAttributes($dest, 'Normal'); [IO.File]::Delete($dest) }
            }
            Copy-Item -LiteralPath $file.FullName -Destination $dest
            $laid++
        }
        $result.overlay = [ordered]@{ path = $Overlay; files = $laid; keptOurs = $kept; hookFromOverlay = [bool]$overlayHook
            chainedBootstrap = $chained }
        Note ("overlay ${Overlay}: $laid files laid over the run folder; ours kept: " +
              "$(if ($kept) { $kept -join ', ' } else { 'none' }); DriverNGHook from the overlay: $([bool]$overlayHook); " +
              "chained bootstrap: $([bool]$chained)")
    }
    # Which DriverNGHook build the run has (the pinned build, or an -Overlay's own).
    $hookFile = Join-Path $run 'plugins\DriverNGHook.asi'
    if (Test-Path -LiteralPath $hookFile) {
        $result.driverNGHook = [ordered]@{ sha256 = (Get-FileHash -LiteralPath $hookFile).Hash; bytes = (Get-Item -LiteralPath $hookFile).Length }
    }
    Clear-ReadOnly $run
    if ($extended) {
        # Copies from the VM's read-only repo share are writable only after Clear-ReadOnly.
        $ini = Join-Path $run 'plugins\dsfcars.ini'
        if (-not [DsfGuest]::WritePrivateProfileString('archive', 'vehicle_archive', 'plugins\vehicles.sp', $ini)) {
            throw 'Could not stage vehicle_archive in the run copy of dsfcars.ini'
        }
        Note 'CHNK v4 staged as plugins\vehicles.sp beside vanilla Install\dngvehicles.sp'
    }
    $result.archiveSize = (Get-Item $Archive).Length
    Note 'run folder built'

    # -SaveIn (-Vm only): replace the guest's savegames folder with the staged files before launch.
    $saves = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Ubisoft\Driver San Francisco\reloaded\savegames'
    if ($SaveIn) {
        if ($OnHost) { throw '-SaveIn is for -Vm only (never overwrite the host profile savegames)' }
        if (-not (Test-Path -LiteralPath (Join-Path $SaveIn 'autosave.dat') -PathType Leaf)) {
            throw "-SaveIn has no autosave.dat: $SaveIn"
        }
        New-Item -ItemType Directory -Force -Path $saves | Out-Null
        Get-ChildItem -LiteralPath $saves -File -ErrorAction SilentlyContinue | Remove-Item -Force
        foreach ($file in Get-ChildItem -LiteralPath $SaveIn -File) {
            $dest = Join-Path $saves $file.Name
            Copy-Item -LiteralPath $file.FullName -Destination $dest -Force
            [IO.File]::SetAttributes($dest, 'Normal')
        }
        $staged = @(Get-ChildItem -LiteralPath $saves -File | ForEach-Object Name | Sort-Object)
        $result.saveIn = $staged
        Note "save staged from ${SaveIn}: $($staged -join ', ')"
    }

    # Launch and wait for the window.
    $result.stage = 'launch'
    # A guest Start menu left open (run 20261022-223030: a Windows key stuck down from an
    # earlier session) takes every Enter press. Release both Windows keys and close it.
    foreach ($vk in 0x5B, 0x5C) { [DsfGuest]::keybd_event([byte]$vk, 0, 2, [UIntPtr]::Zero) }
    if (-not $OnHost) { [DsfGuest]::keybd_event(0x1B, 0x01, 0, [UIntPtr]::Zero); [DsfGuest]::keybd_event(0x1B, 0x01, 2, [UIntPtr]::Zero) }
    # On the host an elevated window in front (a VPN client, say) would keep the foreground:
    # nothing at medium integrity can take it, not even injected clicks. The shell's
    # "minimize all" reaches it, and the game can take the foreground from the desktop.
    if ($OnHost) { (New-Object -ComObject Shell.Application).MinimizeAll(); Start-Sleep -Seconds 1 }
    Start-Sleep -Milliseconds 300
    $driver = Start-Process (Join-Path $run 'Driver.exe') -WorkingDirectory $run -PassThru
    $deadline = (Get-Date).AddSeconds(90)
    do {
        Start-Sleep -Milliseconds 250
        $driver.Refresh()
        if ($driver.HasExited) { throw "Driver exited during startup (code $($driver.ExitCode))" }
    } until ($driver.MainWindowHandle -ne 0 -or (Get-Date) -gt $deadline)
    if ($driver.MainWindowHandle -eq 0) { throw 'Driver window did not appear within 90 s' }
    Note 'window up'

    # Enter Story: Driver.exe+0xBE7228 -> engine; +0x240 -> world-sector manager;
    # a first node that isn't the sentinel means the world has loaded.
    $result.stage = 'story'
    $handle = [DsfGuest]::OpenProcess(0x1010, $false, [uint32]$driver.Id)
    $worldReady = {
        $engine = [DsfGuest]::ReadU32($handle, 0x00400000 + 0x00BE7228)
        if ($engine -lt 0x10000) { return $false }
        $manager = [DsfGuest]::ReadU32($handle, $engine + 0x240)
        if ($manager -lt 0x10000) { return $false }
        $first = [DsfGuest]::ReadU32($handle, $manager + 0x347F0)
        return $first -ge 0x10000 -and $first -ne ($manager + 0x347EC)
    }
    Start-Sleep -Seconds 5
    # Presses Enter until the Story world is up; returns the presses. No fixed deadline (it was
    # 150 s): on a busy host a healthy load took up to 156 s and the 150 s cut killed loads that
    # were still growing. A load counts as progressing while Driver.exe's private bytes make a
    # new high (+4 MB); in 361 VM loads that loaded (2026-10-26 to -29) the longest gap between
    # highs was 49 s, while hung loads sat flat for 87 s and more. -StorySeconds caps the stage
    # in any case. A load after quitting to the main menu (-MenuKeys Reload) starts from the
    # last world's memory, which it frees first: there any move of 4 MB counts.
    function Enter-StoryWorld([string]$shotPrefix = 'frontend', [switch]$Again) {
        $pulses = 0
        $storyStart = Get-Date
        $deadline = $storyStart.AddSeconds($StorySeconds)
        $privateHigh = 0; $mark = -1; $lastHigh = $storyStart
        while (-not (& $worldReady)) {
            $driver.Refresh()
            if ($driver.HasExited) { throw "Driver exited in the frontend (code $($driver.ExitCode))" }
            if (Test-CrashDialog) { $result.crashed = $true; throw "game crashed while loading (DriverNGHook fatal error dialog)" }
            $privateMB = [math]::Round($driver.PrivateMemorySize64 / 1MB)
            if ($Again) {
                if ($mark -lt 0 -or [math]::Abs($privateMB - $mark) -gt 4) { $mark = $privateMB; $lastHigh = Get-Date }
                if ($privateMB -gt $privateHigh) { $privateHigh = $privateMB }
            }
            else {
                if ($privateMB -gt $privateHigh + 4) { $privateHigh = $privateMB; $lastHigh = Get-Date }
                $result.storySeconds = [math]::Round(((Get-Date) - $storyStart).TotalSeconds)
                $result.storyPrivateMB = $privateHigh
            }
            $seconds = [math]::Round(((Get-Date) - $storyStart).TotalSeconds)
            if (((Get-Date) - $lastHigh).TotalSeconds -gt $StallSeconds) {
                $result.storyStalled = $true
                throw "Story world not ready: load stalled (Driver.exe private bytes no new high above $privateHigh MB for $StallSeconds s, $seconds s in, $pulses Enter presses)"
            }
            if ((Get-Date) -gt $deadline) { throw "Story world not ready after $StorySeconds s ($pulses Enter presses; still loading, $privateHigh MB)" }
            [DsfGuest]::Tap((Get-GameWindow), 0x0D, 0x1C)
            $pulses++
            if ($pulses % 5 -eq 0) { Save-Shot ("{0}-{1:D2}.png" -f $shotPrefix, $pulses) }
            for ($i = 0; $i -lt 20 -and -not (& $worldReady); $i++) { Start-Sleep -Milliseconds 250 }
        }
        return $pulses
    }
    # The world can come up paused (the PAUSED menu over it): the probe then waits in wait_level for
    # good, and the zoom presses only move the menu's cursor (issue #589). While the game is paused the
    # game's user Lua updates stop, so the probe's Driver.log lines (a "zap level" line every 4 ticks
    # in wait_level) stop too. After the go, until the probe says it saw it: when no probe line has come
    # for -PauseQuietSeconds, the world is taken as paused and Esc (the menu's back, i.e. resume) is
    # tapped. A running game is never sent Esc, which would open the menu. result.json "unpause" counts them.
    function Resume-PausedWorld {
        $logFile = Join-Path $RunPath 'Driver.log'
        $pos = 0; $lastLine = Get-Date; $start = Get-Date; $presses = 0
        while (((Get-Date) - $start).TotalSeconds -lt 180) {
            Start-Sleep -Seconds 1
            $text = ''
            try {
                $stream = [IO.File]::Open($logFile, 'Open', 'Read', 'ReadWrite')
                try {
                    if ($stream.Length -lt $pos) { $pos = 0 }
                    [void]$stream.Seek($pos, 'Begin')
                    $bytes = New-Object byte[] ($stream.Length - $pos)
                    $read = $stream.Read($bytes, 0, $bytes.Length); $pos += $read
                    $text = [Text.Encoding]::UTF8.GetString($bytes, 0, $read)
                } finally { $stream.Dispose() }
            } catch { }
            if ($text -match '\[dsfforza\] (harness go after|no go from the harness|id \d+: spawn returned|id \d+: PLAYER IS DRIVING|done|error)') {
                if ($presses) { Note "unpause: the probe goes on after $presses Esc" }
                return
            }
            if ($text -match '\[dsfforza\] ') { $lastLine = Get-Date; continue }
            if (((Get-Date) - $lastLine).TotalSeconds -lt $PauseQuietSeconds) { continue }
            $driver.Refresh()
            if ($driver.HasExited -or $presses -ge 4) { return }
            $presses++; $result.unpause = $presses
            Save-Shot ("paused-{0:D2}.png" -f $presses)
            [DsfGuest]::Tap((Get-GameWindow), 0x1B, 0x01)
            Note "unpause: no probe line for $PauseQuietSeconds s after the go; Esc ($presses)"
            $lastLine = Get-Date
        }
        Note 'unpause: the probe never said it saw the go'
    }

    $pulses = Enter-StoryWorld
    $result.enterPresses = $pulses
    Note "story world ready after $pulses presses"
    if ($extended) {
        # An unavailable redirect deliberately falls back to the stock file.
        # Reaching Story mode alone cannot verify a staged test archive.
        $archiveLog = Join-Path $RunPath 'plugins\dsfcars.log'
        $result.vehicleArchiveOpened = (Test-Path -LiteralPath $archiveLog) -and
            (Select-String -LiteralPath $archiveLog -SimpleMatch '(vehicle root v4)' -Quiet)
        if (-not $result.vehicleArchiveOpened) {
            throw 'The plugin did not confirm opening the staged vehicle root v4. Check plugins\dsfcars.log.'
        }
        Note 'plugin confirmed vehicle root v4'
    }
    Start-Sleep -Seconds 8
    Save-Shot 'story.png'

    # A loaded save starts in the Shift overview; press Up (ZOOM IN) to descend.
    for ($zoom = 1; $zoom -le $ZoomPresses; $zoom++) {
        [DsfGuest]::Tap((Get-GameWindow), 0x26, 0x48, $true)
        Start-Sleep -Seconds 4
        Save-Shot ("zoom-{0:D2}.png" -f $zoom)
    }
    if ($ZoomPresses) { Note "pressed Up $ZoomPresses times" }
    # The probe spawns its first car once this file exists (clonetest.lua harnessGo): before, it did
    # as soon as the camera was at street level, so the first car's chase view and -Views were over
    # before the first shot below, and the last Up presses drove it.
    if ($Probe) {
        [IO.File]::WriteAllText((Join-Path $RunPath 'Common\UserLuaScripts\dsfcars\go.lua'), "return { go = 1 }`r`n")
        Note 'probe go'
        Resume-PausedWorld
    }

    # Wait for the probe (or just watch the game for -WaitSeconds).
    $result.stage = 'observe'
    if ($Probe) {
        $script:captionShots = $true
        $result.shotCaptionPx = $captionPx
        $result.ui = if ($Ui -or $MenuKeys) { 'shown' } else { 'hidden' }
    }
    $log = Join-Path $run 'Driver.log'
    $deadline = (Get-Date).AddSeconds($WaitSeconds)
    $shot = 0
    # Throttle: Up is an extended key (scan 0x48), W is scan 0x11.
    $key = switch ($DriveKey) { 'W' { @(0x57, 0x11, $false) } 'Left' { @(0x25, 0x4B, $true) } 'Right' { @(0x27, 0x4D, $true) } default { @(0x26, 0x48, $true) } }
    $cockpits = 0; $holdUntil = $null
    # -Dyno: read Driver.log incrementally (it grows by a line per Lua update while a car runs)
    # and, for each "dyno <id> r<k> ready" line, hold the throttle, then the brake.
    $logPos = 0; $dynoQueue = [System.Collections.Generic.Queue[string]]::new()
    $brakeKey = @(0x28, 0x50, $true)
    $keyCodes = @{ Up = @(0x26, 0x48, $true); Down = @(0x28, 0x50, $true); Left = @(0x25, 0x4B, $true)
        Right = @(0x27, 0x4D, $true); Space = @(0x20, 0x39, $false); Shift = @(0xA0, 0x2A, $false)
        W = @(0x57, 0x11, $false); A = @(0x41, 0x1E, $false); S = @(0x53, 0x1F, $false); D = @(0x44, 0x20, $false)
        Enter = @(0x0D, 0x1C, $false); Esc = @(0x1B, 0x01, $false); Tab = @(0x09, 0x0F, $false)
        Q = @(0x51, 0x10, $false); E = @(0x45, 0x12, $false) }
    # A name missing here would be sent as key code 0, i.e. nothing, for the whole run.
    $keyNames = @("$MenuKeys,$QuitKeys" -split ',' | ForEach-Object { ($_ -split ':')[0] }) +
        @($DynoKeys -split '[;,]' | ForEach-Object { ($_ -split ':')[0] -split '\+' })
    foreach ($name in ($keyNames | Where-Object { $_ -and $_ -ne 'None' -and $_ -ne 'Reload' })) {
        if (-not $keyCodes.ContainsKey($name)) { throw "unknown key '$name' in -MenuKeys/-DynoKeys (known: $(($keyCodes.Keys | Sort-Object) -join ' '))" }
    }
    # -DynoKeys: one schedule per run, steps 'Key+Key:seconds'. A key is pressed when a
    # step needs it and released when the next step doesn't (no re-pressing in between),
    # so step boundaries are as sharp as keybd_event allows (about 0.15 s per key change).
    # Step times: seconds, or '@mph': as long as this car took to reach that speed in its
    # run 1 (the acceleration run, from its 'dy <id> 1 ...' lines), so every car meets a
    # manoeuvre at the same speed. Keys 'None' = no key held (throttle lifted).
    $runOne = @{}
    $dynoDone = @{}
    function Get-StepSeconds([string]$text, [string]$car) {
        if (-not $text.StartsWith('@')) { return [double]$text }
        $target = [double]$text.Substring(1)
        $trace = $runOne[$car]
        if (-not $trace) { return 5.0 }
        # From the last standstill before the target speed: the run-1 trace can open with
        # the car reversing on the previous car's brake key (run 20261022-175640).
        $start = $null
        foreach ($pt in $trace) {
            if ($pt[1] -le 1.0) { $start = $pt[0] }
            elseif ($null -ne $start -and $pt[1] * 2.23694 -ge $target) { return ($pt[0] - $start) * 0.008 }
        }
        return 5.0
    }
    function Invoke-KeySteps([string]$schedule, [string]$car) {
        $held = @()
        try {
            foreach ($step in ($schedule -split ',')) {
                $names, $seconds = $step -split ':'
                $seconds = Get-StepSeconds $seconds $car
                $want = @(if ($names -ne 'None') { $names -split '\+' })
                foreach ($k in @($held | Where-Object { $want -notcontains $_ })) {
                    $spec = $keyCodes[$k]; [DsfGuest]::Release((Get-GameWindow), $spec[0], $spec[1], $spec[2])
                }
                foreach ($k in @($want | Where-Object { $held -notcontains $_ })) {
                    $spec = $keyCodes[$k]; [DsfGuest]::Hold((Get-GameWindow), $spec[0], $spec[1], $spec[2])
                }
                $held = $want
                $until = (Get-Date).AddSeconds([double]$seconds)
                if ([double]$seconds -ge $ShotSeconds) {
                    $name = "observe-{0:D2}.png" -f (++$script:shot)
                    Save-Shot $name; Note "$name ($names)"
                }
                while ((Get-Date) -lt $until) { Start-Sleep -Milliseconds 10 }
            }
        }
        finally {
            foreach ($k in $held) { $spec = $keyCodes[$k]; [DsfGuest]::Release((Get-GameWindow), $spec[0], $spec[1], $spec[2]) }
        }
    }
    function Read-LogTail {
        if (-not (Test-Path $log)) { return @() }
        $stream = [IO.File]::Open($log, 'Open', 'Read', 'ReadWrite')
        try {
            if ($stream.Length -lt $script:logPos) { $script:logPos = 0 }
            $rem = $stream.Length - $script:logPos
            if ($rem -le 0) { return @() }
            [void]$stream.Seek($script:logPos, 'Begin')
            $bytes = New-Object byte[] $rem
            $read = 0
            while ($read -lt $bytes.Length) {
                $n = $stream.Read($bytes, $read, $bytes.Length - $read)
                if ($n -le 0) { break }
                $read += $n
            }
        }
        finally { $stream.Dispose() }
        $cut = if ($read -gt 0) { [Array]::LastIndexOf($bytes, [byte]10, $read - 1) } else { -1 }
        if ($cut -lt 0) { return @() }
        $script:logPos += $cut + 1
        return [Text.Encoding]::UTF8.GetString($bytes, 0, $cut).Split("`n")
    }
    # -Lights: for each "[dsfforza.lights] id N: ready K phases" line, ask lightstest.lua for
    # phases 1..K in turn (dsfcars\lightsync.lua, re-read by the Lua every update) and take two
    # shots per phase 0.7 s apart (indicators blink), then tell it to finish (-1).
    $lightSync = Join-Path $RunPath 'Common\UserLuaScripts\dsfcars\lightsync.lua'
    # The game reads lightsync.lua every update (io.open), so a write can hit a sharing
    # violation (a run died on one at vanilla 171 phase 10). Retry for up
    # to 5 s, then note the miss and go on: the Lua advances by itself after its timeout.
    function Set-LightSync([int]$phase) {
        $text = "return { phase = $phase }`r`n"
        for ($try = 1; $try -le 100; $try++) {
            try {
                $stream = [IO.File]::Open($lightSync, 'Create', 'Write', 'ReadWrite')
                try { $bytes = [Text.Encoding]::ASCII.GetBytes($text); $stream.Write($bytes, 0, $bytes.Length) }
                finally { $stream.Dispose() }
                if ($try -gt 1) { Note "lights: lightsync.lua phase $phase written after $try tries" }
                return $true
            }
            catch [System.IO.IOException] { Start-Sleep -Milliseconds 50 }
            catch [System.UnauthorizedAccessException] { Start-Sleep -Milliseconds 50 }
        }
        Note "lights: lightsync.lua phase $phase NOT written (file locked for 5 s)"
        return $false
    }
    # Real-driving lamps before any setLights call on the car, once in daylight (sync 90) and
    # once under the dark mood (91); lightstest.lua puts the car back on its spot for each.
    # From rest: idle, throttle, brake while rolling forward, brake into reverse, throttle
    # out of the reverse (braking), idle. Shots lights-<id>-k<d|n><step>.png; the Lua logs
    # the distance moved per update and isReversing meanwhile.
    function Invoke-LightKeys([int]$id, [string]$tag) {
        # keys | seconds | shots ('seconds-into-step:name ...')
        $steps = @(
            "None|2.5|2.0:${tag}0idle",
            "Up|2.2|1.6:${tag}6throttle",
            "Down|3.0|0.25:${tag}1brake 0.7:${tag}2brake 2.7:${tag}3reverse",
            "Up|0.7|0.35:${tag}4brakeup",
            "None|2.5|2.2:${tag}5idle"
        )
        $held = @()
        try {
            foreach ($step in $steps) {
                $names, $seconds, $shotText = $step -split '\|'
                $seconds = [double]$seconds
                $shots = @($shotText -split ' ' | Where-Object { $_ } | ForEach-Object { $at, $label = $_ -split ':'; ,@([double]$at, $label) })
                $want = @(if ($names -ne 'None') { $names -split '\+' })
                foreach ($k in @($held | Where-Object { $want -notcontains $_ })) {
                    $spec = $keyCodes[$k]; [DsfGuest]::Release((Get-GameWindow), $spec[0], $spec[1], $spec[2])
                }
                foreach ($k in @($want | Where-Object { $held -notcontains $_ })) {
                    $spec = $keyCodes[$k]; [DsfGuest]::Hold((Get-GameWindow), $spec[0], $spec[1], $spec[2])
                }
                $held = $want
                $t0 = Get-Date
                foreach ($shotAt in $shots) {
                    $wait = $shotAt[0] - ((Get-Date) - $t0).TotalSeconds
                    if ($wait -gt 0) { Start-Sleep -Milliseconds ([int](1000 * $wait)) }
                    $name = "lights-{0}-{1}.png" -f $id, $shotAt[1]
                    Save-Shot $name; Note "lights: $name ($names)"
                }
                $wait = $seconds - ((Get-Date) - $t0).TotalSeconds
                if ($wait -gt 0) { Start-Sleep -Milliseconds ([int](1000 * $wait)) }
            }
        }
        finally {
            foreach ($k in $held) { $spec = $keyCodes[$k]; [DsfGuest]::Release((Get-GameWindow), $spec[0], $spec[1], $spec[2]) }
        }
    }
    function Invoke-LightPhases([int]$id, [int]$count, [bool]$noDrive) {
        # "(no drive)" on the ready line (drawdist.lua): phases only, no drive steps.
        foreach ($drive in @(if (-not $noDrive) { @(90, 'd'), @(91, 'n') })) {
            Set-LightSync $drive[0] | Out-Null
            Start-Sleep -Seconds 3
            Invoke-LightKeys $id $drive[1]
        }
        for ($k = 1; $k -le $count; $k++) {
            Set-LightSync $k | Out-Null
            Start-Sleep -Seconds 3
            Save-Shot ("lights-{0}-{1:D2}a.png" -f $id, $k)
            Start-Sleep -Milliseconds 700
            Save-Shot ("lights-{0}-{1:D2}b.png" -f $id, $k)
            Note "lights: id $id phase $k of $count"
        }
        # No traffic phase (removed from lightstest.lua): swapWithModel on a live traffic car
        # crashed the game and AddVehicleToCarrier on a spawned car returned false. Check converted traffic with
        # -TrafficIds instead (research/lights.md).
        Set-LightSync -1 | Out-Null
        Start-Sleep -Seconds 2
    }
    function Add-DynoReady {
        foreach ($line in (Read-LogTail)) {
            if ($line -match '\[dsfforza\] dyno \d+ r\d+ ready') { $dynoQueue.Enqueue($line.Trim()) }
            elseif ($line -match '\[dsfforza\] dy (\d+) 1 (\d+) ([\d.]+)') {
                if (-not $runOne.ContainsKey($Matches[1])) { $runOne[$Matches[1]] = [System.Collections.Generic.List[object]]::new() }
                $runOne[$Matches[1]].Add(@([int]$Matches[2], [double]$Matches[3]))
            }
        }
    }
    function Invoke-KeyHold($keySpec, [double]$seconds, [string]$what) {
        if ($seconds -le 0) { return }
        $until = (Get-Date).AddSeconds($seconds); $nextShot = (Get-Date).AddSeconds($ShotSeconds)
        try {
            while ((Get-Date) -lt $until) {
                [DsfGuest]::Hold((Get-GameWindow), $keySpec[0], $keySpec[1], $keySpec[2])
                if ((Get-Date) -ge $nextShot) {
                    $name = "observe-{0:D2}.png" -f (++$script:shot)
                    Save-Shot $name; Note "$name ($what)"
                    $nextShot = (Get-Date).AddSeconds($ShotSeconds)
                }
                Start-Sleep -Milliseconds 250
            }
        }
        finally { [DsfGuest]::Release((Get-GameWindow), $keySpec[0], $keySpec[1], $keySpec[2]) }
    }
    try {
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds $ShotSeconds
        $driver.Refresh()
        if ($driver.HasExited) { $result.exitCode = $driver.ExitCode; throw "Driver exited while observing (code $($driver.ExitCode))" }
        if (Test-CrashDialog) { $result.crashed = $true; throw "game crashed (DriverNGHook fatal error dialog)" }
        if ($MenuKeys -and -not $script:menuDone) {
            # -MenuKeys: once a log line matches -MenuTrigger, tap each key ('Enter:2,Right:1.5,...';
            # key:seconds to wait after it) and screenshot after every tap (menu-NN.png).
            if (@(Read-LogTail | Where-Object { $_ -match $MenuTrigger }).Count) {
                $script:menuRound++
                $script:menuDone = $script:menuRound -ge $MenuRounds
                Start-Sleep -Seconds 3
                # Round 1's shots are menu-NN.png, round k's menu<k>-NN.png.
                $menuName = if ($script:menuRound -gt 1) { "menu$($script:menuRound)" } else { 'menu' }
                $menuShot = 0
                Save-Shot ("{0}-{1:D2}.png" -f $menuName, $menuShot)
                foreach ($step in ($MenuKeys -split ',')) {
                    $name, $wait = $step -split ':'
                    if ($name -eq 'Reload') {
                        # Quit to the main menu: wait for the world to go (the keys before may have quit
                        # already), tap -QuitKeys while it is still up (a key the game drops on a busy host, or
                        # a load screen after leaving the garage, leaves it up), then load Story again.
                        $tries = 0
                        $until = (Get-Date).AddSeconds($(if ($QuitKeys) { 20 } else { 120 }))
                        while (& $worldReady) {
                            if ((Get-Date) -ge $until) {
                                if (-not $QuitKeys -or $tries -ge 6) { throw "Reload: the world is still up ($tries tries of -QuitKeys)" }
                                $tries++
                                $quitShot = 0
                                foreach ($quitStep in ($QuitKeys -split ',')) {
                                    $quitName, $quitWait = $quitStep -split ':'
                                    $spec = $keyCodes[$quitName]
                                    [DsfGuest]::Tap((Get-GameWindow), $spec[0], $spec[1], $spec[2])
                                    Start-Sleep -Milliseconds ([int](1000 * [double]$(if ($quitWait) { $quitWait } else { 1.5 })))
                                    if (-not (& $worldReady)) { break }
                                    Save-Shot ("quit{0}-{1}-{2:D2}.png" -f $script:menuRound, $tries, (++$quitShot))
                                }
                                Note "menu: quit keys, try $tries (round $($script:menuRound))"
                                $until = (Get-Date).AddSeconds(30)
                            }
                            Start-Sleep -Milliseconds 500
                        }
                        Note "menu: world gone (round $($script:menuRound))"
                        $again = Enter-StoryWorld "reload$($script:menuRound)-frontend" -Again
                        Note "menu: story world ready again after $again presses (round $($script:menuRound))"
                        $result.reloads = 1 + [int]$result.reloads
                        $deadline = (Get-Date).AddSeconds($WaitSeconds)   # each world gets -WaitSeconds
                        continue
                    }
                    $spec = $keyCodes[$name]
                    [DsfGuest]::Tap((Get-GameWindow), $spec[0], $spec[1], $spec[2])
                    Start-Sleep -Milliseconds ([int](1000 * [double]$(if ($wait) { $wait } else { 1.5 })))
                    Save-Shot ("{0}-{1:D2}.png" -f $menuName, (++$menuShot))
                    Note "menu: $name -> $menuName-$('{0:D2}' -f $menuShot).png"
                }
            }
            Save-Shot ("observe-{0:D2}.png" -f (++$shot))
        }
        elseif ($Lights -and $Probe) {
            foreach ($line in (Read-LogTail)) {
                if ($line -match '\[dsfforza\.lights\] id (\d+): ready (\d+) phases') {
                    Note "lights: $($line.Trim())"
                    Invoke-LightPhases ([int]$Matches[1]) ([int]$Matches[2]) ($line -match '\(no drive\)')
                }
            }
            Save-Shot ("observe-{0:D2}.png" -f (++$shot))
        }
        elseif ($Dyno -and $Probe) {
            Add-DynoReady
            Save-Shot ("observe-{0:D2}.png" -f (++$shot))
            while ($dynoQueue.Count) {
                $ready = $dynoQueue.Dequeue()
                # dyno.lua says "ready" again when it re-places a car that rolled back before
                # the throttle; drive each run once.
                $runKey = if ($ready -match 'dyno (\d+ r\d+) ready') { $Matches[1] } else { $ready }
                if ($dynoDone.ContainsKey($runKey)) { Note "dyno: $runKey again (re-placed), keys already sent"; continue }
                $dynoDone[$runKey] = $true
                Note "dyno: $ready; throttle $DriveSeconds s, brake $BrakeSeconds s"
                if ($DynoKeys) {
                    $runs = @($DynoKeys -split ';')
                    $k = if ($ready -match ' r(\d+) ready') { [int]$Matches[1] } else { 1 }
                    $schedule = $runs[($k - 1) % $runs.Count]
                    $car = if ($ready -match 'dyno (\d+) r') { $Matches[1] } else { '' }
                    Note "dyno keys: $schedule"
                    Invoke-KeySteps $schedule $car
                }
                else {
                    Invoke-KeyHold $key $DriveSeconds 'throttle'
                    Invoke-KeyHold $brakeKey $BrakeSeconds 'brake'
                }
                Note 'dyno: keys released'
                Add-DynoReady
            }
        }
        elseif (($DriveSeconds -gt 0 -or $HoldMph) -and $Probe) {
            $lines = if (Test-Path $log) { @(Get-Content -LiteralPath $log -ErrorAction SilentlyContinue) } else { @() }
            # Driver.log reaches the disk seconds late, so the throttle goes on as soon as
            # the player drives a new car (chase view) and stays on until DriveSeconds
            # after its cockpit view shows up in the log.
            $driving = @($lines | Where-Object { $_ -match '\[dsfforza\] id (\d+): PLAYER IS DRIVING IT' })
            # Not $views: PowerShell names are case-insensitive, and the [string] -Views parameter would
            # turn the list into a string ("" with no match, so $views[-1] would be null).
            $cockpitViews = @($lines | Where-Object { $_ -match '\[dsfforza\] id (\d+): cockpit view on' })
            if ($DriveSeconds -gt 0 -and $driving.Count -gt $cockpitViews.Count) {
                if (-not $holdUntil -or $holdUntil -lt [datetime]::MaxValue) { Note "throttle ($DriveKey) on: $($driving[-1].Trim())" }
                $holdUntil = [datetime]::MaxValue
            }
            elseif ($DriveSeconds -gt 0 -and $cockpitViews.Count -gt $cockpits) {
                $cockpits = $cockpitViews.Count
                $holdUntil = (Get-Date).AddSeconds($DriveSeconds)
                Note "throttle ($DriveKey) held $DriveSeconds s more: $($cockpitViews[-1].Trim())"
            }
            if ($holdUntil) {
                if ((Get-Date) -lt $holdUntil) { [DsfGuest]::Hold((Get-GameWindow), $key[0], $key[1], $key[2]) }
                else { [DsfGuest]::Release((Get-GameWindow), $key[0], $key[1], $key[2]); $holdUntil = $null; Note 'throttle released' }
            }
            $speed = @($lines | Where-Object { $_ -match '\[dsfforza\] id \d+: (cockpit t\d+ speed|holding)' })
            $name = "observe-{0:D2}.png" -f (++$shot)
            Save-Shot $name
            for ($b = 2; $b -le $BurstShots; $b++) { Save-Shot ("observe-{0:D2}-b{1}.png" -f $shot, $b) }
            Note ("$name" + $(if ($holdUntil) { ' (throttle)' } else { '' }) + $(if ($speed.Count) { ' ' + $speed[-1].Trim() } else { '' }))
        }
        else {
            # Which car and view each shot shows: the probe's latest "id N: ..." line.
            $name = "observe-{0:D2}.png" -f (++$shot)
            Save-Shot $name
            $probeLine = if ($Probe -and (Test-Path $log)) {
                Select-String -LiteralPath $log -Pattern '\[dsfforza\] id \d+: ' | Select-Object -Last 1 | ForEach-Object { $_.Line.Trim() -replace '^\[Lua\] \[dsfforza\] ', '' }
            }
            Note "$name $probeLine"
        }
        # Not while -MenuKeys rounds remain: the first world's probe is done long before them.
        if ($Probe -and -not ($MenuKeys -and -not $script:menuDone) -and (Test-Path $log) -and
            (Select-String -LiteralPath $log -Pattern '\[dsfforza\] (done|error)' -Quiet)) {
            Start-Sleep -Seconds 5
            Save-Shot 'probe-finished.png'
            break
        }
    }
    }
    finally {
        if ($holdUntil) { [DsfGuest]::Release((Get-GameWindow), $key[0], $key[1], $key[2]) }
    }
    $result.stage = 'finished'
}
catch {
    $result.error = "$($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber): $($_.InvocationInfo.Line.Trim()))"
    Note "error: $($result.error)"
}
finally {
    if (-not $KeepRunning) { Get-Process Driver -ErrorAction SilentlyContinue | Stop-Process -Force; Wait-Process -Name Driver -Timeout 15 -ErrorAction SilentlyContinue }
    foreach ($path in (Join-Path $RunPath 'Driver.log'), (Join-Path $RunPath 'dsf_enhanced.log')) {
        if (Test-Path $path) { Copy-Item $path $RunDir }
    }
    if ($Asi) { Get-ChildItem (Join-Path $RunPath 'plugins') -Filter *.log -ErrorAction SilentlyContinue | Copy-Item -Destination $RunDir }
    # The guest's save folder (the host profile's copy, or -SaveIn): autosave.dat
    # and dsfcars.asi's side file dsfcars-garage.dat (research/asi.md).
    $saves = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Ubisoft\Driver San Francisco\reloaded\savegames'
    if (($Asi -or $CopySave -or $SaveIn) -and (Test-Path $saves)) {
        $saveOut = New-Item -ItemType Directory -Force -Path (Join-Path $RunDir 'save')
        Get-ChildItem $saves -File -ErrorAction SilentlyContinue | Copy-Item -Destination $saveOut.FullName -Force
        $result.saveOut = @(Get-ChildItem -LiteralPath $saveOut.FullName -File -ErrorAction SilentlyContinue | ForEach-Object Name | Sort-Object)
    }
    # DriverNGHook's crash handler writes a minidump next to the exe.
    Get-ChildItem $RunPath -Filter *.dmp -ErrorAction SilentlyContinue |
        Where-Object LastWriteTime -gt $started | Copy-Item -Destination $RunDir
    # docdump.lua prints the Lua API as "[dsfapi]<TAB>kind<TAB>library<TAB>name<TAB>docs".
    $api = @(Select-String -LiteralPath (Join-Path $RunDir 'Driver.log') -Pattern '^\[Lua\] \[dsfapi\]\t' -ErrorAction SilentlyContinue |
        ForEach-Object { $_.Line -replace '^\[Lua\] \[dsfapi\]\t', '' })
    if ($api.Count) {
        Set-Content (Join-Path $RunDir 'dsfforza-lua-api.tsv') -Encoding UTF8 -Value (@("kind`tlibrary`tname`tdocs") + $api)
    }
    if (Test-Path (Join-Path $RunDir 'Driver.log')) {
        $result.probeLines = @(Select-String -LiteralPath (Join-Path $RunDir 'Driver.log') -Pattern '\[dsfforza\] ' |
            ForEach-Object { $_.Line.Trim() })
    }
    $memorySummary = Stop-MemorySampler
    if ($memorySummary) { $result.memory = $memorySummary }
    $result.running = [bool](Get-Process Driver -ErrorAction SilentlyContinue)
    $result.keysSkipped = [DsfGuest]::Skipped   # presses dropped: the game wasn't in the foreground
    $result.lastClick = [DsfGuest]::LastClick
    $result.seconds = [math]::Round(((Get-Date) - $started).TotalSeconds, 1)
    if ($script:shotCaptions.Count) { $result.shots = $script:shotCaptions }
    $result | ConvertTo-Json -Depth 4 | Set-Content (Join-Path $RunDir 'result.json')
}
