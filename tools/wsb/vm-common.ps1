# Shared by tools\wsb\vm.ps1, vm-build.ps1 and run-series.ps1 -Vm (dot-sourced; sandbox.ps1 uses
# Copy-HostDlls). The pool of test VMs, their guest account, and vmrun helpers that never open a window.
#
# The pool: $env:DSF_VMS, ';'-separated .vmx paths, else those of $VmDefaultPool that exist.
# A VM's id comes from its file name: dsfforza-test is 1, dsfforza-testN is N, any other name is
# itself. Per VM: run mutexes (VM 1 also holds the old single-VM name Local\dsfforza-vm-run, so
# series from older checkouts and new ones exclude each other), a lifecycle mutex for
# Start/Stop/Revert, run folders runs\vm<id>-<stamp>, and C:\Output\vm\<name>\ for setup logs.
# Waiters for a VM queue first come, first served (Enter-VmPool).
# Use-Vm selects the VM the functions below work on ($VmInfo, $VmVmx, $VmDir, $VmName).

$VmDefaultPool = 'C:\VMs\dsfforza-test\dsfforza-test.vmx', 'C:\VMs\dsfforza-test2\dsfforza-test2.vmx'
$VmUser = 'dsf'
$VmPassword = 'dsfforza'          # local account of an offline test VM (tools\wsb\vm\autounattend.xml)
$VmOutputHost = Join-Path $env:LOCALAPPDATA 'Temp\dsfforza-wsb'
# Every pool VM runs with these (research/in-game-tests.md, "VM pool"). Start writes them into a
# powered-off VM's .vmx when they differ, so a reverted snapshot or a new clone gets them too, and
# powers off a running VM whose session has others when no series uses it.
# Graphics memory is the guest's GPU memory: at 512 MB a full roster with dsf_enhanced's world map and
# LODEngineThresholdScale=0.25 reached it (510 MB) and the device was lost and Reset; at 1 GB the same
# run peaked at 597 MB (research/in-game-tests.md, "Guest GPU memory").
$VmSettings = [ordered]@{
    'memsize' = '4096'
    'svga.graphicsMemoryKB' = '1048576'
    'numvcpus' = '4'
    'cpuid.coresPerSocket' = '4'
}

function Get-VmInfo([string]$Vmx) {
    $name = [IO.Path]::GetFileNameWithoutExtension($Vmx)
    $id = if ($name -match '^dsfforza-test(\d*)$') { if ($Matches[1]) { $Matches[1] } else { '1' } } else { $name }
    $run = @("Local\dsfforza-vm-run-$id")
    $lifecycle = "Local\dsfforza-vm-lifecycle-$id"
    if ($id -eq '1') { $run = @('Local\dsfforza-vm-run') + $run; $lifecycle = 'Local\dsfforza-vm-lifecycle' }   # the old names
    [pscustomobject]@{ Id = $id; Name = $name; Vmx = $Vmx; Dir = (Split-Path $Vmx); RunMutexes = $run; LifecycleMutex = $lifecycle }
}

function Get-VmPool {
    # -Select: an id ('2') or name ('dsfforza-test2'); one VM of the pool, or of the default list.
    param([string]$Select)
    $paths = if ($env:DSF_VMS) { @($env:DSF_VMS -split ';' | ForEach-Object { $_.Trim() } | Where-Object { $_ }) }
             else { @($VmDefaultPool | Where-Object { Test-Path -LiteralPath $_ }) }
    $pool = @($paths | ForEach-Object { Get-VmInfo $_ })
    if (-not $Select) { return $pool }
    $found = @(@($pool) + @($VmDefaultPool | ForEach-Object { Get-VmInfo $_ }) | Where-Object { $_.Id -eq $Select -or $_.Name -eq $Select })
    if (-not $found) { throw "no test VM '$Select' (pool: $(($pool | ForEach-Object { "$($_.Id)=$($_.Vmx)" }) -join ', '); set DSF_VMS)" }
    return $found[0]
}

function Use-Vm($Vm) {
    # Point the helpers below at one VM (a Get-VmPool entry, an id or a name).
    if ($Vm -is [string]) { $Vm = Get-VmPool -Select $Vm }
    $script:VmInfo = $Vm
    $script:VmVmx = $Vm.Vmx; $script:VmDir = $Vm.Dir; $script:VmName = $Vm.Name
}
Use-Vm (Get-VmInfo $VmDefaultPool[0])

function Enter-VmMutexes([string[]]$Names, [int]$WaitMs = 0) {
    # All of a VM's run mutexes, or none ($null). Windows releases a mutex whose owner dies.
    $held = @()
    foreach ($name in $Names) {
        $m = New-Object System.Threading.Mutex($false, $name)
        $ok = $false
        try { $ok = $m.WaitOne($(if ($held.Count) { 0 } else { $WaitMs })) } catch [System.Threading.AbandonedMutexException] { $ok = $true }
        if (-not $ok) { Exit-VmMutexes $held; $m.Dispose(); return $null }
        $held += $m
    }
    return , $held
}

function Exit-VmMutexes($Held) {
    foreach ($m in @($Held)) { if ($m) { try { $m.ReleaseMutex() } catch { }; $m.Dispose() } }
}

# The wait queue (first come, first served). Each waiter for a VM writes a ticket file into
# $VmQueueDir under the queue lock; a VM goes to the oldest live ticket whose pool has it, so a
# later series can't take a VM an earlier one is waiting for, and a series pinned to VM 1 doesn't
# hold up a later one that can use VM 2. Only that oldest waiter waits on the VM's mutex (kernel
# waits of a few seconds, then it looks at the queue again); the rest poll the queue. (Waiting
# on the mutex alone was not fair: PowerShell runs scripts on an STA thread, whose waits pump
# messages, and a waiter woken by an APC loses its place.) Tickets of dead processes
# are dropped. Series from checkouts without the queue still take the mutexes directly
# (Local\dsfforza-vm-run for VM 1), so they exclude queued series but don't queue themselves.
# queue.log in $VmOutputHost\vm records each ticket and which VM it got.
$VmQueueDir = Join-Path $VmOutputHost 'vm\queue'
$VmQueueLog = Join-Path $VmOutputHost 'vm\queue.log'

function Enter-VmQueueLock {
    # Held for a few file operations only. Windows releases it if its owner dies.
    $lock = New-Object System.Threading.Mutex($false, 'Local\dsfforza-vm-queue')
    try { if (-not $lock.WaitOne([TimeSpan]::FromMinutes(2))) { $lock.Dispose(); throw 'the VM queue lock is held for 2 minutes' } }
    catch [System.Threading.AbandonedMutexException] { }
    return $lock
}

function Exit-VmQueueLock($Lock) { $Lock.ReleaseMutex(); $Lock.Dispose() }

function Write-VmQueueLog([string]$Text) {
    try { Add-Content -LiteralPath $VmQueueLog "$(Get-Date -Format 'yyyy-MM-ddTHH:mm:ss.fff') [$PID] $Text" } catch { }
}

function Get-VmQueue {
    # Live tickets, oldest first (call under the queue lock). A ticket whose process is gone, or
    # whose pid now belongs to another process, is deleted.
    New-Item -ItemType Directory -Force -Path $VmQueueDir | Out-Null
    @(foreach ($file in Get-ChildItem -LiteralPath $VmQueueDir -Filter '*.json' -File | Sort-Object Name) {
        $ticket = try { Get-Content -LiteralPath $file.FullName -Raw | ConvertFrom-Json } catch { $null }
        $process = if ($ticket) { Get-Process -Id $ticket.pid -ErrorAction SilentlyContinue }
        $alive = $process -and $(try { $process.StartTime.ToUniversalTime().Ticks -eq [long]$ticket.started } catch { $true })
        if (-not $alive) {
            Remove-Item -LiteralPath $file.FullName -ErrorAction SilentlyContinue
            if ($ticket) { Write-VmQueueLog "dropped the ticket $($file.BaseName) of a dead process ($($ticket.pid), $($ticket.label))" }
            continue
        }
        $ticket | Add-Member -NotePropertyName file -NotePropertyValue $file.FullName -PassThru
    })
}

function Test-VmQueued([string]$Name) {
    # Whether a series is queued for this VM (vm.ps1 StopIdle leaves such a VM running).
    $lock = Enter-VmQueueLock
    try { return [bool]@(Get-VmQueue | Where-Object { $_.vms -contains $Name }).Count } finally { Exit-VmQueueLock $lock }
}

function Enter-VmPool {
    # Take a VM of $Pool, first come, first served (the queue above): of the VMs no earlier
    # ticket waits for, a free one at once, running ones first (no boot, no extra RAM), then in
    # pool order; else wait for the first of them to come free. Returns @{ Vm; Mutexes } or $null
    # after $Timeout. -Say gets the 'waiting' lines; -Label names the caller in queue.log.
    param([object[]]$Pool, [TimeSpan]$Timeout, [scriptblock]$Say = { param($t) $t | Out-Host }, [string]$Label = '')
    $names = @($Pool | ForEach-Object Name)
    $started = (Get-Process -Id $PID).StartTime.ToUniversalTime().Ticks
    $lock = Enter-VmQueueLock
    try {
        [void](Get-VmQueue)   # creates the folder, drops dead tickets
        # Named by time, so the folder lists in arrival order; under the lock, so names never tie.
        $id = '{0:D19}-{1}' -f [DateTime]::UtcNow.Ticks, $PID
        $ticketFile = Join-Path $VmQueueDir "$id.json"
        [ordered]@{ pid = $PID; started = $started; vms = $names; label = $Label; queued = (Get-Date).ToString('s') } |
            ConvertTo-Json -Compress | Set-Content -LiteralPath $ticketFile
        Write-VmQueueLog "ticket $id queued for $($names -join ', ') ($Label)"
    } finally { Exit-VmQueueLock $lock }

    $deadline = (Get-Date) + $Timeout
    $said = ''
    $running = (Invoke-Vmrun @('list') -Quiet).Out -split "`r?`n" | ForEach-Object { $_.Trim() }
    $Pool = @($Pool | Where-Object { $running -contains $_.Vmx }) + @($Pool | Where-Object { $running -notcontains $_.Vmx })
    try {
        while ($true) {
            # The VMs this ticket is first in line for.
            $lock = Enter-VmQueueLock
            try {
                $ahead = @(Get-VmQueue | Where-Object { [IO.Path]::GetFileName($_.file) -lt "$id.json" } |
                    Where-Object { @($_.vms | Where-Object { $names -contains $_ }).Count })
                $mine = @($Pool | Where-Object { $n = $_.Name; -not @($ahead | Where-Object { $_.vms -contains $n }).Count })
                if ($mine) {
                    foreach ($vm in $mine) {
                        $held = Enter-VmMutexes $vm.RunMutexes
                        if ($held) {
                            Remove-Item -LiteralPath $ticketFile -ErrorAction SilentlyContinue; $ticketFile = $null
                            Write-VmQueueLog "ticket $id took $($vm.Name)"
                            return @{ Vm = $vm; Mutexes = $held }
                        }
                    }
                }
            } finally { Exit-VmQueueLock $lock }
            if ((Get-Date) -ge $deadline) { break }

            $line = if ($mine) { "waiting for a free VM ($(($mine | ForEach-Object Name) -join ', ') busy; next in line)..." }
                    else { "waiting for a free VM ($($names -join ', ') busy; $($ahead.Count) series queued ahead)..." }
            if ($line -ne $said) { & $Say $line; $said = $line }
            $left = [math]::Max(0, [math]::Min(5000, [int]($deadline - (Get-Date)).TotalMilliseconds))
            if (-not $mine) { Start-Sleep -Milliseconds ([math]::Min(2000, [math]::Max(1, $left))); continue }

            # First in line: wait in the kernel for the first mutex of each such VM, a few seconds
            # at a time, so a VM that comes free is taken at once (also against series from
            # checkouts without the queue, which wait on the mutex directly).
            $first = @($mine | ForEach-Object { New-Object System.Threading.Mutex($false, $_.RunMutexes[0]) })
            try { $index = [System.Threading.WaitHandle]::WaitAny([System.Threading.WaitHandle[]]$first, $left) }
            catch [System.Threading.AbandonedMutexException] { $index = $_.Exception.MutexIndex }
            if ($index -eq [System.Threading.WaitHandle]::WaitTimeout) { $first | ForEach-Object { $_.Dispose() }; continue }
            $vm = $mine[$index]
            $held = @($first[$index])
            for ($i = 0; $i -lt $first.Count; $i++) { if ($i -ne $index) { $first[$i].Dispose() } }
            # VM 1's second name: only taken by holders of the first, so normally free at once.
            $rest = if ($vm.RunMutexes.Count -gt 1) { Enter-VmMutexes $vm.RunMutexes[1..($vm.RunMutexes.Count - 1)] }
            if ($vm.RunMutexes.Count -eq 1 -or $rest) {
                $lock = Enter-VmQueueLock
                try { Remove-Item -LiteralPath $ticketFile -ErrorAction SilentlyContinue; $ticketFile = $null }
                finally { Exit-VmQueueLock $lock }
                Write-VmQueueLog "ticket $id took $($vm.Name)"
                return @{ Vm = $vm; Mutexes = @($held + @($rest | Where-Object { $_ })) }
            }
            Exit-VmMutexes $held
        }
        Write-VmQueueLog "ticket $id timed out"
        return $null
    } finally {
        if ($ticketFile) { Remove-Item -LiteralPath $ticketFile -ErrorAction SilentlyContinue }
    }
}

function Copy-HostDlls {
    # 32-bit runtime pieces the guests (sandbox and VM) lack; run-test.ps1 copies them next to the
    # run copy of Driver.exe from C:\Output\HostDll: DirectX 9 extras for the game, the VC++ 2015+
    # runtime for DriverNGHook.asi. Unchanged files are left alone: another VM's run may be reading them.
    $dlls = Join-Path $VmOutputHost 'HostDll'
    New-Item -ItemType Directory -Force -Path $dlls | Out-Null
    foreach ($file in Get-Item C:\Windows\SysWOW64\d3dx9_36.dll, C:\Windows\SysWOW64\xinput1_3.dll,
        C:\Windows\SysWOW64\msvcp140.dll, C:\Windows\SysWOW64\vcruntime140.dll) {
        $copy = Get-Item -LiteralPath (Join-Path $dlls $file.Name) -ErrorAction SilentlyContinue
        if ($copy -and $copy.Length -eq $file.Length -and $copy.LastWriteTimeUtc -eq $file.LastWriteTimeUtc) { continue }
        Copy-Item -LiteralPath $file.FullName -Destination $dlls -Force
    }
}

function Get-VmwareDir {
    foreach ($key in 'HKLM:\SOFTWARE\WOW6432Node\VMware, Inc.\VMware Workstation', 'HKLM:\SOFTWARE\VMware, Inc.\VMware Workstation') {
        $path = (Get-ItemProperty $key -ErrorAction SilentlyContinue).InstallPath
        if ($path -and (Test-Path (Join-Path $path 'vmrun.exe'))) { return $path.TrimEnd('\') }
    }
    foreach ($path in "${env:ProgramFiles(x86)}\VMware\VMware Workstation", "$env:ProgramFiles\VMware\VMware Workstation") {
        if (Test-Path (Join-Path $path 'vmrun.exe')) { return $path }
    }
    throw 'VMware Workstation (vmrun.exe) is not installed'
}

function Format-VmrunArgument([string]$a) {
    # MSVCRT quoting, which vmrun's argv parsing undoes.
    if ($a -ne '' -and $a -notmatch '[\s"]') { return $a }
    '"' + (($a -replace '(\\*)"', '$1$1\"') -replace '(\\+)$', '$1$1') + '"'
}

function Invoke-Vmrun {
    # vmrun without a console window; output captured. -Guest adds the guest login,
    # -Quiet returns failures instead of throwing.
    param([Parameter(Mandatory, Position = 0)] [string[]]$VmrunArgs, [switch]$Guest, [switch]$Quiet, [int]$Timeout = 600)
    $all = @('-T', 'ws')
    if ($Guest) { $all += '-gu', $VmUser, '-gp', $VmPassword }
    $all += $VmrunArgs
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = Join-Path (Get-VmwareDir) 'vmrun.exe'
    $info.Arguments = ($all | ForEach-Object { Format-VmrunArgument "$_" }) -join ' '
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $process = [System.Diagnostics.Process]::Start($info)
    $stdout = $process.StandardOutput.ReadToEndAsync()
    $stderr = $process.StandardError.ReadToEndAsync()
    if (-not $process.WaitForExit($Timeout * 1000)) {
        try { $process.Kill() } catch { }
        $result = [pscustomobject]@{ Exit = -1; Out = "vmrun timed out after $Timeout s: $($VmrunArgs -join ' ')" }
    } else {
        $process.WaitForExit()
        $result = [pscustomobject]@{ Exit = $process.ExitCode; Out = ($stdout.Result + $stderr.Result).Trim() }
    }
    if ($result.Exit -ne 0 -and -not $Quiet) {
        throw "vmrun $($VmrunArgs[0]) failed (exit $($result.Exit)): $($result.Out)"
    }
    return $result
}

function Test-VmRunning {
    $list = (Invoke-Vmrun @('list') -Quiet).Out -split "`r?`n"
    return [bool]($list | Where-Object { $_.Trim() -ieq $VmVmx })
}

# VMware Workstation's vmrun can report these transiently for a running VM right after a cold
# boot while VMware Tools / vmware-authd settle (issue #620). Only retried while Test-VmRunning
# still lists the VM; a genuinely powered-off VM fails on the first attempt with no sleep.
$VmTransientErrorPattern = 'The virtual machine is not powered on|VMware Tools are not running'
$VmTransientRetries = 3
$VmTransientBackoffSeconds = @(2, 5, 10)

function Test-VmTransientError([string]$Out) {
    return $Out -match $VmTransientErrorPattern
}

function Get-VmRetryDelay([int]$Attempt, [int[]]$BackoffSeconds) {
    if ($null -eq $BackoffSeconds -or $BackoffSeconds.Count -eq 0) { return 0 }
    return $BackoffSeconds[[math]::Min($Attempt - 1, $BackoffSeconds.Count - 1)]
}

function Invoke-VmrunWithRetry {
    # Bounded retry around Invoke-Vmrun for idempotent VM/guest ops (copyFileFromHostToGuest,
    # setSharedFolderState) when vmrun transiently says the VM is not powered on or Tools are not
    # running while Test-VmRunning still lists the VM. Non-transient errors and genuinely stopped
    # VMs fail immediately without sleeping.
    param(
        [Parameter(Mandatory, Position = 0)] [string[]]$VmrunArgs,
        [switch]$Guest,
        [int]$Timeout = 600,
        [int]$Retries = $VmTransientRetries,
        [int[]]$BackoffSeconds = $VmTransientBackoffSeconds,
        [scriptblock]$Say = { param($t) $t | Out-Host }
    )
    $attempt = 0
    while ($true) {
        $attempt++
        $r = Invoke-Vmrun $VmrunArgs -Guest:$Guest -Quiet -Timeout $Timeout
        if ($r.Exit -eq 0) { return $r }
        $transient = Test-VmTransientError $r.Out
        if (-not $transient -or $attempt -gt $Retries -or -not (Test-VmRunning)) {
            $after = if ($attempt -gt 1) { " after $attempt attempts" } else { '' }
            throw "vmrun $($VmrunArgs[0]) failed$after (exit $($r.Exit)): $($r.Out)"
        }
        $delay = Get-VmRetryDelay $attempt $BackoffSeconds
        & $Say "  ${VmName}: vmrun $($VmrunArgs[0]) transient failure (attempt $attempt/$($Retries + 1), VM still listed as running): $($r.Out); retrying in ${delay}s"
        if ($delay -gt 0) { Start-Sleep -Seconds $delay }
    }
}

function Copy-VmFileToGuest {
    param(
        [Parameter(Mandatory, Position = 0)] [string]$HostPath,
        [Parameter(Mandatory, Position = 1)] [string]$GuestPath,
        [int]$Timeout = 600,
        [int]$Retries = $VmTransientRetries,
        [int[]]$BackoffSeconds = $VmTransientBackoffSeconds,
        [scriptblock]$Say = { param($t) $t | Out-Host }
    )
    Invoke-VmrunWithRetry @('copyFileFromHostToGuest', $VmVmx, $HostPath, $GuestPath) -Guest `
        -Timeout $Timeout -Retries $Retries -BackoffSeconds $BackoffSeconds -Say $Say
}

function Test-VmSession {
    # Tools answering and the autologon desktop up: explorer and a vmtoolsd owned by the user
    # (the session instance runProgramInGuest -interactive needs). Workstation 26's
    # checkToolsState says "installed" even while Tools runs, and the process list shows no
    # command-line arguments, so both are matched loosely.
    if ((Invoke-Vmrun @('checkToolsState', $VmVmx) -Quiet -Timeout 60).Out -notmatch 'running|installed') { return $false }
    $procs = Invoke-Vmrun @('listProcessesInGuest', $VmVmx) -Guest -Quiet -Timeout 60
    $user = [regex]::Escape($VmUser)
    return $procs.Exit -eq 0 -and $procs.Out -match "(?im)owner=[^,]*\\$user, cmd=.*explorer\.exe" -and
        $procs.Out -match "(?im)owner=[^,]*\\$user, cmd=.*vmtoolsd\.exe"
}

function Enter-VmLifecycle {
    # Start/Stop/Revert of the selected VM one at a time (released by Windows if the owner dies).
    $mutex = New-Object System.Threading.Mutex($false, $VmInfo.LifecycleMutex)
    try { if (-not $mutex.WaitOne([TimeSpan]::FromMinutes(15))) { throw "timed out waiting for another Start/Stop of $VmName" } }
    catch [System.Threading.AbandonedMutexException] { }
    return $mutex
}

function Get-VmProcesses {
    # vmware-vmx is started by the vmware-authd service, and a normal process can't read its
    # command line; the first line of the VM's vmware.log names its pid.
    $first = Get-Content -LiteralPath (Join-Path $VmDir 'vmware.log') -TotalCount 1 -ErrorAction SilentlyContinue
    if ($first -notmatch '\bpid=(\d+)') { return @() }
    @(Get-Process -Id ([int]$Matches[1]) -ErrorAction SilentlyContinue | Where-Object ProcessName -eq 'vmware-vmx')
}

function Set-VmPriority([string]$Priority = 'BelowNormal') {
    # The VM yields to whatever the user runs. vmware-vmx is started by vmware-authd, so this needs
    # admin rights and is normally refused (ignored). The vmx can only ask for normal or Idle
    # (priority.ungrabbed = "low"), and Idle starved the VM under host builds; vm-build.ps1 uses normal.
    foreach ($p in Get-VmProcesses) {
        try { $p.PriorityClass = $Priority } catch { }
    }
}

function Get-VmPriority {
    # Base priority (8 normal, 6 below normal, 4 idle) and host RAM of the selected VM's vmware-vmx.
    (Get-VmProcesses | ForEach-Object {
        "vmware-vmx $($_.Id) base priority $($_.BasePriority), working set $([math]::Round($_.WorkingSet64 / 1GB, 2)) GB"
    }) -join '; '
}

function Set-VmxValues([hashtable]$Values, [string]$Vmx = $VmVmx) {
    # Replace or append "key = value" lines (only while the VM is off). Returns the keys changed.
    $lines = [System.Collections.Generic.List[string]](Get-Content -LiteralPath $Vmx)
    $changed = @()
    foreach ($key in $Values.Keys) {
        $line = "$key = `"$($Values[$key])`""
        $at = -1
        for ($i = 0; $i -lt $lines.Count; $i++) { if ($lines[$i] -match "^\s*$([regex]::Escape($key))\s*=") { $at = $i; break } }
        if ($at -ge 0 -and $lines[$at] -eq $line) { continue }
        if ($at -ge 0) { $lines[$at] = $line } else { $lines.Add($line) }
        $changed += $key
    }
    if ($changed) { [IO.File]::WriteAllLines($Vmx, $lines) }
    return $changed
}

function Get-VmSessionSettings {
    # The $VmSettings keys as the selected VM's current session runs with them: vmware.log's DICT
    # block of the .vmx at power-on (the .vmx itself may have been rewritten since). Empty when the
    # log has none.
    $log = Join-Path $VmDir 'vmware.log'
    $found = [ordered]@{}
    if (-not (Test-Path -LiteralPath $log)) { return $found }
    $inConfig = $false
    # vmware-vmx keeps the log open for writing.
    $reader = [IO.StreamReader]::new([IO.FileStream]::new($log, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]'ReadWrite, Delete'))
    try {
        while ($null -ne ($line = $reader.ReadLine())) {
            if ($line -match 'DICT --- (\S+)') { if ($inConfig) { break }; $inConfig = $Matches[1] -eq 'CONFIGURATION'; continue }
            if ($inConfig -and $line -match 'DICT\s+(\S+) = "(.*)"\s*$' -and $VmSettings.Contains($Matches[1])) { $found[$Matches[1]] = $Matches[2] }
        }
    } finally { $reader.Dispose() }
    return $found
}

function Get-VmStaleSettings {
    # "key = session value" for each $VmSettings key the running session has otherwise.
    $session = Get-VmSessionSettings
    @($VmSettings.Keys | Where-Object { $session.Contains($_) -and $session[$_] -ne $VmSettings[$_] } |
        ForEach-Object { "$_ = $($session[$_]) (wanted $($VmSettings[$_]))" })
}

function Wait-VmSession([int]$Seconds = 600) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while (-not (Test-VmSession)) {
        if ((Get-Date) -gt $deadline) { throw "the VM's desktop session is not up after $Seconds s" }
        Start-Sleep -Seconds 5
    }
}

# On the Windows Hypervisor Platform, VMware syncs the vCPUs' TSCs while the guest boots. When
# that takes over 1 ms three times in a row (the host is busy, e.g. the other VM runs a game),
# vmware.log says this and the VM traps every RDTSC for the rest of the session: the guest runs
# at about half speed and its disk at a third, so the game's spooler falls behind (cockpits drawn
# without their interior, mission cars not spooled in time; research/in-game-tests.md, "Slow VM
# sessions"). Only a new power-on clears it.
$VmTscTrapLine = 'Falling back to always trapping RDTSCs'

function Test-VmTscTrapped {
    # Whether the selected VM's current session (vmware.log is rewritten at each power-on) traps RDTSCs.
    $log = Join-Path $VmDir 'vmware.log'
    if (-not (Test-Path -LiteralPath $log)) { return $false }
    return [bool](Select-String -LiteralPath $log -SimpleMatch -Pattern $VmTscTrapLine -Quiet)
}

function Test-VmUnused {
    # No series holds the VM's run mutexes, or this thread does (run-series.ps1 calls vm.ps1 Start
    # in its own process while it holds them; mutexes are re-entrant for their owner).
    $held = Enter-VmMutexes $VmInfo.RunMutexes
    if (-not $held) { return $false }
    Exit-VmMutexes $held
    return $true
}

function Start-VmHeadless([string]$Priority = 'BelowNormal', [int]$Boots = 3) {
    # Powers the VM on unless it runs, waits for the desktop session, and powers it off and on
    # again (up to $Boots power-ons) while its session traps RDTSCs ($VmTscTrapLine) and no other
    # series uses it. A running VM whose session has other $VmSettings (started by a checkout with
    # older ones) is powered off first when no other series uses it, so it starts with these.
    if ((Test-VmRunning) -and ($stale = Get-VmStaleSettings)) {
        if (Test-VmUnused) { "  ${VmName}: running with $($stale -join ', '); powering it off to apply the settings"; Stop-Vm | Out-Null }
        else { "  WARNING: ${VmName} runs with $($stale -join ', '); a series is using it, left running" }
    }
    for ($boot = 1; ; $boot++) {
        if (-not (Test-VmRunning)) {
            $changed = Set-VmxValues $VmSettings
            if ($changed) { "  ${VmName}: set $(($changed | ForEach-Object { "$_ = $($VmSettings[$_])" }) -join ', ')" }
            Invoke-Vmrun @('start', $VmVmx, 'nogui') -Timeout 600 | Out-Null
        }
        Set-VmPriority $Priority
        Wait-VmSession
        if (-not (Test-VmTscTrapped)) { return }
        $why = "${VmName}: this session traps RDTSCs (vmware.log: TSC sync failed at power-on), so it runs at about half speed"
        if ($boot -ge $Boots) { "  WARNING: $why; still so after $Boots power-ons, left running"; return }
        if (-not (Test-VmUnused)) { "  WARNING: $why; a series is using it, left running"; return }
        "  ${why}: powering it off and on again"
        Stop-Vm | Out-Null
    }
}

function Stop-Vm {
    if (-not (Test-VmRunning)) { return 'not running' }
    $soft = Invoke-Vmrun @('stop', $VmVmx, 'soft') -Quiet -Timeout 180
    if (Test-VmRunning) { Invoke-Vmrun @('stop', $VmVmx, 'hard') -Quiet -Timeout 120 | Out-Null; return "stopped (hard; soft said: $($soft.Out))" }
    return 'stopped'
}

function Set-VmRepoShare([string]$Path) {
    # The guest's C:\Repo is the shared folder "Repo", which vm-build.ps1 points at the checkout it
    # ran from. A series from another checkout (a git worktree) must see that one: its out\ builds
    # and its harness scripts. A marker file proves the guest sees $Path.
    $Path = (Resolve-Path -LiteralPath $Path).Path
    Invoke-VmrunWithRetry @('setSharedFolderState', $VmVmx, 'Repo', $Path, 'readonly') | Out-Null
    $name = "vm-share-$([guid]::NewGuid().ToString('N').Substring(0, 8))"
    $marker = Join-Path $Path "out\$name"
    New-Item -ItemType Directory -Force -Path (Split-Path $marker) | Out-Null
    Set-Content -LiteralPath $marker $Path
    try {
        $seen = $false
        for ($try = 1; $try -le 10 -and -not $seen; $try++) {
            $r = Invoke-Vmrun @('fileExistsInGuest', $VmVmx, "C:\Repo\out\$name") -Guest -Quiet -Timeout 60
            $seen = $r.Exit -eq 0 -and $r.Out -match 'exists' -and $r.Out -notmatch 'not exist'
            if (-not $seen) { Start-Sleep -Seconds 2 }
        }
        if (-not $seen) { throw "the VM's C:\Repo does not show $Path after setSharedFolderState" }
    } finally { Remove-Item -LiteralPath $marker -ErrorAction SilentlyContinue }
}

function Invoke-VmScript {
    # The command line goes into a wrapper script copied into the guest, so no quoting passes
    # through vmrun; the wrapper starts the real script hidden in the user's desktop session
    # and hands back its exit code. Arguments are joined like sandbox.ps1 does for wsb exec.
    # -RetryTransient also retries runProgramInGuest on transient vmrun errors while the VM is
    # still listed as running (safe for idempotent setup scripts such as setup-vm.ps1; omitted
    # for run-test.ps1 so a mid-run Tools drop cannot launch a second game run).
    param(
        [Parameter(Position = 0)] [string]$GuestScript,
        [Parameter(Position = 1)] [string[]]$GuestArguments = @(),
        [Parameter(Position = 2)] [int]$Timeout = 3600,
        [switch]$RetryTransient,
        [int]$Retries = $VmTransientRetries,
        [int[]]$BackoffSeconds = $VmTransientBackoffSeconds,
        [scriptblock]$Say = { param($t) $t | Out-Host }
    )
    $commandLine = "-NoProfile -ExecutionPolicy Bypass -File $GuestScript $($GuestArguments -join ' ')"
    $id = [guid]::NewGuid().ToString('N').Substring(0, 8)
    $wrapper = Join-Path $env:TEMP "dsfforza-vm-exec-$id.ps1"
    $guestWrapper = "C:\dsf\exec-$id.ps1"
    @(
        "`$p = Start-Process powershell.exe -ArgumentList '$($commandLine -replace "'", "''")' -WindowStyle Hidden -Wait -PassThru"
        'exit $p.ExitCode'
    ) | Set-Content -LiteralPath $wrapper -Encoding UTF8
    try {
        Copy-VmFileToGuest $wrapper $guestWrapper -Retries $Retries -BackoffSeconds $BackoffSeconds -Say $Say | Out-Null
        # Right after logon the session's vmtoolsd runs before VMware counts the user as logged in
        # interactively; that error is retried for up to 3 minutes.
        $retryUntil = (Get-Date).AddMinutes(3)
        $transientAttempt = 0
        do {
            $r = Invoke-Vmrun @('runProgramInGuest', $VmVmx, '-interactive', 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe',
                '-WindowStyle', 'Hidden', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $guestWrapper) -Guest -Quiet -Timeout $Timeout
            $notYet = $r.Out -match 'must be logged in interactively'
            if ($notYet) {
                if ((Get-Date) -ge $retryUntil) { break }
                Start-Sleep -Seconds 10
                continue
            }
            if ($r.Exit -eq 0) { break }
            if ($RetryTransient -and (Test-VmTransientError $r.Out) -and $transientAttempt -lt $Retries -and (Test-VmRunning)) {
                $transientAttempt++
                $delay = Get-VmRetryDelay $transientAttempt $BackoffSeconds
                & $Say "  ${VmName}: vmrun runProgramInGuest transient failure (attempt $transientAttempt/$($Retries + 1), VM still listed as running): $($r.Out); retrying in ${delay}s"
                if ($delay -gt 0) { Start-Sleep -Seconds $delay }
                continue
            }
            break
        } while ($true)
        Invoke-Vmrun @('deleteFileInGuest', $VmVmx, $guestWrapper) -Guest -Quiet -Timeout 60 | Out-Null
        if ($r.Exit -ne 0 -or $r.Out -match 'non-zero exit code') { throw "guest command failed ($($r.Out)): $commandLine" }
        return $r.Out
    } finally { Remove-Item -LiteralPath $wrapper -ErrorAction SilentlyContinue }
}

function Start-Detached([string]$Script, [string]$Arguments) {
    # A hidden PowerShell outside this process tree and job (through WMI; a tool that kills the
    # caller's tree leaves it alone), as host-session.ps1 starts its watcher.
    $commandLine = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Script`" $Arguments"
    try {
        $startup = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ ShowWindow = [uint16]0 }
        $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $commandLine; ProcessStartupInformation = $startup }
        if ($r.ReturnValue -eq 0) { return }
    } catch { }
    Start-Process powershell.exe -ArgumentList "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Script`" $Arguments" -WindowStyle Hidden
}

function Get-VmIdleMinutes {
    # $env:DSF_VM_IDLE_MINUTES: a VM no series has used for that long is powered off (run-series.ps1
    # -Vm arms it at the end of each series); unset: 15; a negative number: never.
    if ("$env:DSF_VM_IDLE_MINUTES" -match '^\s*-?\d+\s*$') { return [int]$env:DSF_VM_IDLE_MINUTES }
    return 15
}
