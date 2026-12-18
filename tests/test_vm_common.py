"""tools/wsb/vm-common.ps1: bounded retry on transient vmrun guest-ops failures while the VM is
still listed as running (issue #620), vs immediate failure when the VM is genuinely powered off or
the error is non-transient. Offline, a few seconds.

uv run python -m tests vm_common
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

from dsfforza import REPO

WSB = REPO / "tools" / "wsb"
VM_COMMON = WSB / "vm-common.ps1"
VM_PS1 = WSB / "vm.ps1"
RUN_SERIES = WSB / "run-series.ps1"

VMX = r"C:\VMs\dsfforza-test2\dsfforza-test2.vmx"


def _run_ps(script: str) -> tuple[dict, str]:
    """Dot-source vm-common.ps1 with stubbed Invoke-Vmrun and Start-Sleep, run script, return (JSON, stdout)."""
    with tempfile.TemporaryDirectory() as tmp:
        result_file = Path(tmp, "result.json")
        prelude = (
            "$ErrorActionPreference = 'Stop'\n"
            f". '{VM_COMMON}'\n"
            f"Use-Vm (Get-VmInfo '{VMX}')\n"
            "$script:Calls = [System.Collections.Generic.List[string]]::new()\n"
            "$script:Sleeps = [System.Collections.Generic.List[int]]::new()\n"
            "$script:Logs = [System.Collections.Generic.List[string]]::new()\n"
            "$script:Say = { param($t) $script:Logs.Add($t) }\n"
            "function Start-Sleep { param([int]$Seconds = 0, [int]$Milliseconds = 0) $script:Sleeps.Add($Seconds) }\n"
            f"$script:ResultFile = '{result_file}'\n"
            "function Write-Result($obj) { $obj | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $script:ResultFile -Encoding UTF8 }\n"
        )
        ps_file = Path(tmp, "case.ps1")
        ps_file.write_text(prelude + script, encoding="utf-8")
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_file)],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result_file.read_text(encoding="utf-8-sig")), result.stdout


def test_powershell_scripts_parse_cleanly():
    paths = ", ".join(f"'{p}'" for p in (VM_COMMON, VM_PS1, RUN_SERIES))
    script = f"""
$errors = @()
foreach ($path in @({paths})) {{
    $tokens = $null; $errs = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile($path, [ref]$tokens, [ref]$errs)
    foreach ($e in $errs) {{ $errors += "$path`:$($e.Extent.StartLineNumber): $($e.Message)" }}
}}
Write-Result ([pscustomobject]@{{ errors = @($errors) }})
"""
    got, _ = _run_ps(script)
    assert got["errors"] == [], got["errors"]


def test_copy_to_guest_clean_pass_on_first_try():
    script = """
function Invoke-Vmrun {
    param([string[]]$VmrunArgs, [switch]$Guest, [switch]$Quiet, [int]$Timeout = 600)
    $script:Calls.Add($VmrunArgs[0])
    return [pscustomobject]@{ Exit = 0; Out = '' }
}
$r = Copy-VmFileToGuest 'C:\\tmp\\a.ps1' 'C:\\dsf\\a.ps1' -Say $script:Say
Write-Result ([pscustomobject]@{
    exit = $r.Exit
    calls = @($script:Calls)
    sleeps = @($script:Sleeps)
    logs = @($script:Logs)
})
"""
    got, _ = _run_ps(script)
    assert got["exit"] == 0
    assert got["calls"] == ["copyFileFromHostToGuest"]
    assert got["sleeps"] == []
    assert got["logs"] == []


def test_copy_to_guest_recovers_after_transient_not_powered_on():
    script = f"""
$script:copyCount = 0
function Invoke-Vmrun {{
    param([string[]]$VmrunArgs, [switch]$Guest, [switch]$Quiet, [int]$Timeout = 600)
    $cmd = $VmrunArgs[0]
    $script:Calls.Add($cmd)
    if ($cmd -eq 'list') {{
        return [pscustomobject]@{{ Exit = 0; Out = "Total running VMs: 1`n{VMX}" }}
    }}
    $script:copyCount++
    if ($script:copyCount -le 2) {{
        return [pscustomobject]@{{ Exit = -1; Out = "Error: The virtual machine is not powered on: {VMX}" }}
    }}
    return [pscustomobject]@{{ Exit = 0; Out = '' }}
}}
$r = Copy-VmFileToGuest 'C:\\tmp\\a.ps1' 'C:\\dsf\\a.ps1' -Say $script:Say
Write-Result ([pscustomobject]@{{
    exit = $r.Exit
    calls = @($script:Calls)
    sleeps = @($script:Sleeps)
    logs = @($script:Logs)
}})
"""
    got, _ = _run_ps(script)
    assert got["exit"] == 0
    assert got["calls"] == [
        "copyFileFromHostToGuest",
        "list",
        "copyFileFromHostToGuest",
        "list",
        "copyFileFromHostToGuest",
    ]
    assert got["sleeps"] == [2, 5]
    assert len(got["logs"]) == 2
    assert "attempt 1/4" in got["logs"][0]
    assert "VM still listed as running" in got["logs"][0]
    assert "retrying in 2s" in got["logs"][0]
    assert "attempt 2/4" in got["logs"][1]
    assert "retrying in 5s" in got["logs"][1]


def test_copy_to_guest_fails_promptly_when_vm_genuinely_powered_off():
    script = f"""
function Invoke-Vmrun {{
    param([string[]]$VmrunArgs, [switch]$Guest, [switch]$Quiet, [int]$Timeout = 600)
    $cmd = $VmrunArgs[0]
    $script:Calls.Add($cmd)
    if ($cmd -eq 'list') {{
        return [pscustomobject]@{{ Exit = 0; Out = 'Total running VMs: 0' }}
    }}
    return [pscustomobject]@{{ Exit = -1; Out = "Error: The virtual machine is not powered on: {VMX}" }}
}}
$err = $null
try {{ Copy-VmFileToGuest 'C:\\tmp\\a.ps1' 'C:\\dsf\\a.ps1' -Say $script:Say | Out-Null }}
catch {{ $err = $_.Exception.Message }}
Write-Result ([pscustomobject]@{{
    err = $err
    calls = @($script:Calls)
    sleeps = @($script:Sleeps)
    logs = @($script:Logs)
}})
"""
    got, _ = _run_ps(script)
    assert got["err"] is not None
    assert "vmrun copyFileFromHostToGuest failed (exit -1)" in got["err"]
    assert "after" not in got["err"]
    assert got["calls"] == ["copyFileFromHostToGuest", "list"]
    assert got["sleeps"] == []
    assert got["logs"] == []


def test_copy_to_guest_stops_immediately_if_vm_stops_mid_retry():
    script = f"""
$script:listCount = 0
function Invoke-Vmrun {{
    param([string[]]$VmrunArgs, [switch]$Guest, [switch]$Quiet, [int]$Timeout = 600)
    $cmd = $VmrunArgs[0]
    $script:Calls.Add($cmd)
    if ($cmd -eq 'list') {{
        $script:listCount++
        if ($script:listCount -eq 1) {{
            return [pscustomobject]@{{ Exit = 0; Out = "Total running VMs: 1`n{VMX}" }}
        }}
        return [pscustomobject]@{{ Exit = 0; Out = 'Total running VMs: 0' }}
    }}
    return [pscustomobject]@{{ Exit = -1; Out = "Error: The virtual machine is not powered on: {VMX}" }}
}}
$err = $null
try {{ Copy-VmFileToGuest 'C:\\tmp\\a.ps1' 'C:\\dsf\\a.ps1' -Say $script:Say | Out-Null }}
catch {{ $err = $_.Exception.Message }}
Write-Result ([pscustomobject]@{{
    err = $err
    calls = @($script:Calls)
    sleeps = @($script:Sleeps)
    logs = @($script:Logs)
}})
"""
    got, _ = _run_ps(script)
    assert "after 2 attempts" in got["err"]
    assert got["calls"] == ["copyFileFromHostToGuest", "list", "copyFileFromHostToGuest", "list"]
    assert got["sleeps"] == [2]
    assert len(got["logs"]) == 1


def test_copy_to_guest_gives_up_after_bounded_retries():
    script = f"""
function Invoke-Vmrun {{
    param([string[]]$VmrunArgs, [switch]$Guest, [switch]$Quiet, [int]$Timeout = 600)
    $cmd = $VmrunArgs[0]
    $script:Calls.Add($cmd)
    if ($cmd -eq 'list') {{
        return [pscustomobject]@{{ Exit = 0; Out = "Total running VMs: 1`n{VMX}" }}
    }}
    return [pscustomobject]@{{ Exit = -1; Out = 'Error: VMware Tools are not running in the guest' }}
}}
$err = $null
try {{ Copy-VmFileToGuest 'C:\\tmp\\a.ps1' 'C:\\dsf\\a.ps1' -Say $script:Say | Out-Null }}
catch {{ $err = $_.Exception.Message }}
Write-Result ([pscustomobject]@{{
    err = $err
    calls = @($script:Calls)
    sleeps = @($script:Sleeps)
    logs = @($script:Logs)
}})
"""
    got, _ = _run_ps(script)
    assert "vmrun copyFileFromHostToGuest failed after 4 attempts (exit -1)" in got["err"]
    assert got["calls"] == [
        "copyFileFromHostToGuest",
        "list",
        "copyFileFromHostToGuest",
        "list",
        "copyFileFromHostToGuest",
        "list",
        "copyFileFromHostToGuest",
    ]
    assert got["sleeps"] == [2, 5, 10]
    assert len(got["logs"]) == 3


def test_copy_to_guest_does_not_retry_non_transient_error():
    script = """
function Invoke-Vmrun {
    param([string[]]$VmrunArgs, [switch]$Guest, [switch]$Quiet, [int]$Timeout = 600)
    $script:Calls.Add($VmrunArgs[0])
    return [pscustomobject]@{ Exit = -1; Out = 'Error: Invalid user name or password for the guest OS' }
}
$err = $null
try { Copy-VmFileToGuest 'C:\\tmp\\a.ps1' 'C:\\dsf\\a.ps1' -Say $script:Say | Out-Null }
catch { $err = $_.Exception.Message }
Write-Result ([pscustomobject]@{
    err = $err
    calls = @($script:Calls)
    sleeps = @($script:Sleeps)
    logs = @($script:Logs)
})
"""
    got, _ = _run_ps(script)
    assert "Invalid user name or password" in got["err"]
    assert got["calls"] == ["copyFileFromHostToGuest"]
    assert got["sleeps"] == []
    assert got["logs"] == []


def test_invoke_vmscript_retries_transient_wrapper_copy_and_program():
    script = f"""
$script:copyCount = 0
$script:runCount = 0
function Invoke-Vmrun {{
    param([string[]]$VmrunArgs, [switch]$Guest, [switch]$Quiet, [int]$Timeout = 600)
    $cmd = $VmrunArgs[0]
    $script:Calls.Add($cmd)
    if ($cmd -eq 'list') {{
        return [pscustomobject]@{{ Exit = 0; Out = "Total running VMs: 1`n{VMX}" }}
    }}
    if ($cmd -eq 'copyFileFromHostToGuest') {{
        $script:copyCount++
        if ($script:copyCount -eq 1) {{
            return [pscustomobject]@{{ Exit = -1; Out = "Error: The virtual machine is not powered on: {VMX}" }}
        }}
        return [pscustomobject]@{{ Exit = 0; Out = '' }}
    }}
    if ($cmd -eq 'runProgramInGuest') {{
        $script:runCount++
        if ($script:runCount -eq 1) {{
            return [pscustomobject]@{{ Exit = -1; Out = 'Error: VMware Tools are not running in the guest' }}
        }}
        return [pscustomobject]@{{ Exit = 0; Out = 'profile ok' }}
    }}
    return [pscustomobject]@{{ Exit = 0; Out = '' }}
}}
$out = Invoke-VmScript -GuestScript 'C:\\Repo\\tools\\wsb\\guest\\setup-vm.ps1' `
    -GuestArguments @('-Phase', 'Profile') -Timeout 300 -RetryTransient -Say $script:Say
Write-Result ([pscustomobject]@{{
    out = $out
    calls = @($script:Calls)
    sleeps = @($script:Sleeps)
    logs = @($script:Logs)
}})
"""
    got, _ = _run_ps(script)
    assert got["out"] == "profile ok"
    assert got["calls"] == [
        "copyFileFromHostToGuest",
        "list",
        "copyFileFromHostToGuest",
        "runProgramInGuest",
        "list",
        "runProgramInGuest",
        "deleteFileInGuest",
    ]
    assert got["sleeps"] == [2, 2]
    assert len(got["logs"]) == 2
    assert "copyFileFromHostToGuest" in got["logs"][0]
    assert "runProgramInGuest" in got["logs"][1]


def test_invoke_vmscript_retry_transient_fails_promptly_when_powered_off():
    script = f"""
function Invoke-Vmrun {{
    param([string[]]$VmrunArgs, [switch]$Guest, [switch]$Quiet, [int]$Timeout = 600)
    $cmd = $VmrunArgs[0]
    $script:Calls.Add($cmd)
    if ($cmd -eq 'list') {{
        return [pscustomobject]@{{ Exit = 0; Out = 'Total running VMs: 0' }}
    }}
    if ($cmd -eq 'runProgramInGuest') {{
        return [pscustomobject]@{{ Exit = -1; Out = "Error: The virtual machine is not powered on: {VMX}" }}
    }}
    return [pscustomobject]@{{ Exit = 0; Out = '' }}
}}
$err = $null
try {{
    Invoke-VmScript -GuestScript 'C:\\Repo\\tools\\wsb\\guest\\setup-vm.ps1' `
        -GuestArguments @('-Phase', 'Profile') -Timeout 300 -RetryTransient -Say $script:Say | Out-Null
}} catch {{ $err = $_.Exception.Message }}
Write-Result ([pscustomobject]@{{
    err = $err
    calls = @($script:Calls)
    sleeps = @($script:Sleeps)
    logs = @($script:Logs)
}})
"""
    got, _ = _run_ps(script)
    assert "not powered on" in got["err"]
    assert got["calls"] == ["copyFileFromHostToGuest", "runProgramInGuest", "list", "deleteFileInGuest"]
    assert got["sleeps"] == []
    assert got["logs"] == []


def test_invoke_vmscript_without_retry_transient_does_not_relaunch_program():
    """run-test.ps1 omits -RetryTransient: wrapper copy still retries, but a mid-run Tools drop
    during runProgramInGuest fails immediately so run-series.ps1 can wait on events.json instead
    of starting a duplicate game run."""
    script = f"""
$script:copyCount = 0
function Invoke-Vmrun {{
    param([string[]]$VmrunArgs, [switch]$Guest, [switch]$Quiet, [int]$Timeout = 600)
    $cmd = $VmrunArgs[0]
    $script:Calls.Add($cmd)
    if ($cmd -eq 'list') {{
        return [pscustomobject]@{{ Exit = 0; Out = "Total running VMs: 1`n{VMX}" }}
    }}
    if ($cmd -eq 'copyFileFromHostToGuest') {{
        $script:copyCount++
        if ($script:copyCount -eq 1) {{
            return [pscustomobject]@{{ Exit = -1; Out = "Error: The virtual machine is not powered on: {VMX}" }}
        }}
        return [pscustomobject]@{{ Exit = 0; Out = '' }}
    }}
    if ($cmd -eq 'runProgramInGuest') {{
        return [pscustomobject]@{{ Exit = -1; Out = 'Error: VMware Tools are not running in the guest' }}
    }}
    return [pscustomobject]@{{ Exit = 0; Out = '' }}
}}
$err = $null
try {{
    Invoke-VmScript -GuestScript 'C:\\Repo\\tools\\wsb\\guest\\run-test.ps1' -Timeout 300 -Say $script:Say | Out-Null
}} catch {{ $err = $_.Exception.Message }}
Write-Result ([pscustomobject]@{{
    err = $err
    calls = @($script:Calls)
    sleeps = @($script:Sleeps)
}})
"""
    got, _ = _run_ps(script)
    assert "VMware Tools are not running" in got["err"]
    assert got["calls"] == [
        "copyFileFromHostToGuest",
        "list",
        "copyFileFromHostToGuest",
        "runProgramInGuest",
        "deleteFileInGuest",
    ]
    assert got["sleeps"] == [2]


def test_set_vm_repo_share_retries_transient_shared_folder_error():
    with tempfile.TemporaryDirectory() as tmp:
        script = f"""
$script:shareCount = 0
function Invoke-Vmrun {{
    param([string[]]$VmrunArgs, [switch]$Guest, [switch]$Quiet, [int]$Timeout = 600)
    $cmd = $VmrunArgs[0]
    $script:Calls.Add($cmd)
    if ($cmd -eq 'list') {{
        return [pscustomobject]@{{ Exit = 0; Out = "Total running VMs: 1`n{VMX}" }}
    }}
    if ($cmd -eq 'setSharedFolderState') {{
        $script:shareCount++
        if ($script:shareCount -eq 1) {{
            return [pscustomobject]@{{ Exit = -1; Out = "Error: The virtual machine is not powered on: {VMX}" }}
        }}
        return [pscustomobject]@{{ Exit = 0; Out = '' }}
    }}
    if ($cmd -eq 'fileExistsInGuest') {{
        return [pscustomobject]@{{ Exit = 0; Out = 'The file exists.' }}
    }}
    return [pscustomobject]@{{ Exit = 0; Out = '' }}
}}
Set-VmRepoShare '{tmp}' | Out-Null
$leftover = @(Get-ChildItem -LiteralPath (Join-Path '{tmp}' 'out') -ErrorAction SilentlyContinue | ForEach-Object Name)
Write-Result ([pscustomobject]@{{
    calls = @($script:Calls)
    sleeps = @($script:Sleeps)
    leftover = @($leftover)
}})
"""
        got, stdout = _run_ps(script)
    assert got["calls"] == ["setSharedFolderState", "list", "setSharedFolderState", "fileExistsInGuest"]
    assert got["sleeps"] == [2]
    assert got["leftover"] == []
    # Default -Say uses Out-Host, so retry logs stay visible even when callers pipe to Out-Null.
    assert "vmrun setSharedFolderState transient failure (attempt 1/4, VM still listed as running)" in stdout
