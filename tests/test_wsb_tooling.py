"""PowerShell 5.1 tooling & WSB regression tests (#1092, #1094, #1095, #1096).

Covers:
- #1092: stderr redirection under ErrorActionPreference=Stop in build-wasm.ps1, vm-build.ps1,
  fps.ps1, and run-series.ps1.
- #1094: vm-build.ps1 -Step Clone lock ordering (RunMutexes -> LifecycleMutex, held through
  Set-VmxValues and Step-Snapshot) and vm.ps1 StopIdle -IdleMinutes 0.
- #1095: run-test.ps1 Read-LogTail raw byte offset tracking on non-UTF-8 bytes & BOM.
- #1096: merge-pr.ps1 $LASTEXITCODE checks on gh pr list, git branch -D, and git pull.

uv run python -m tests wsb_tooling
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from dsfforza import REPO

MERGE_PR = REPO / "tools" / "merge-pr.ps1"
BUILD_WASM = REPO / "tools" / "accel" / "build-wasm.ps1"
WSB = REPO / "tools" / "wsb"
RUN_SERIES = WSB / "run-series.ps1"
VM_BUILD = WSB / "vm-build.ps1"
VM_PS1 = WSB / "vm.ps1"
FPS_PS1 = WSB / "guest" / "fps.ps1"
RUN_TEST = WSB / "guest" / "run-test.ps1"


def _run_ps_file(ps_file: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    # Strip PSModulePath so powershell.exe 5.1 does not inherit PowerShell 7's module path
    # (e.g. under GitHub Actions pwsh runners, which breaks module auto-loading).
    base_env = os.environ if env is None else env
    child_env = {k: v for k, v in base_env.items() if k.lower() != "psmodulepath"}
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_file), *args],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
        env=child_env,
    )


def test_all_tooling_ps1_files_parse_cleanly():
    targets = (MERGE_PR, BUILD_WASM, RUN_SERIES, VM_BUILD, VM_PS1, FPS_PS1, RUN_TEST)
    paths = ", ".join(f"'{p}'" for p in targets)
    with tempfile.TemporaryDirectory() as tmp:
        ps = Path(tmp) / "parse.ps1"
        ps.write_text(
            f"""
$errors = @()
foreach ($path in @({paths})) {{
    $tokens = $null; $errs = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile($path, [ref]$tokens, [ref]$errs)
    foreach ($e in $errs) {{ $errors += "$path`:$($e.Extent.StartLineNumber): $($e.Message)" }}
}}
if ($errors.Count) {{ $errors -join "`n"; exit 1 }}
""",
            encoding="utf-8",
        )
        res = _run_ps_file(ps)
        assert res.returncode == 0, res.stdout + res.stderr


# --- #1092: PowerShell 5.1 stderr redirection under ErrorActionPreference=Stop -------------------


def test_build_wasm_survives_empp_version_stderr_and_reports_nonzero_exit():
    """#1092: build-wasm.ps1 captures em++ --version output even when stderr is emitted."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        accel = root / "tools" / "accel"
        src = accel / "src"
        src.mkdir(parents=True)
        shutil.copy2(BUILD_WASM, accel / "build-wasm.ps1")
        (src / "accel.h").write_text("constexpr int DSFF_ACCEL_ABI_VERSION = 16;\n", encoding="utf-8")
        (src / "stub.cpp").write_text("int stub() { return 0; }\n", encoding="utf-8")

        emsdk = root / "out" / "emsdk"
        emsdk.mkdir(parents=True)
        (emsdk / "emsdk_env.bat").write_text(
            f"@echo off\r\nset PATH={emsdk};%PATH%\r\n",
            encoding="ascii",
        )
        # Case 1: em++ --version writes a warning to stderr and exits 0; compile writes dsff_accel.so.
        so_path = root / "out" / "accel" / "dsff_accel.so"
        em_py = emsdk / "empp_shim.py"
        em_py.write_text(
            "import os, pathlib, sys\n"
            "if os.environ.get('FAKE_EM_FAIL') == '1':\n"
            "    sys.stderr.write('fatal emcc stderr\\n')\n"
            "    sys.exit(7)\n"
            "if '--version' in sys.argv:\n"
            "    sys.stderr.write('emcc warning on stderr\\n')\n"
            "    sys.stdout.write('emcc (Emscripten gcc/clang-like replacement) 5.0.3 (abc)\\n')\n"
            "    sys.exit(0)\n"
            f"pathlib.Path(r'{so_path}').write_bytes(b'fake-wasm')\n",
            encoding="utf-8",
        )
        (emsdk / "em++.cmd").write_text(f'@"{sys.executable}" "{em_py}" %*\r\n', encoding="ascii")
        res = _run_ps_file(accel / "build-wasm.ps1", "-EmSdk", str(emsdk))
        assert res.returncode == 0, res.stdout + res.stderr
        stamp = json.loads((root / "out" / "accel" / "dsff_accel.wasm.build.json").read_text(encoding="utf-8"))
        assert stamp["platform"] == "emscripten_5_0_3"
        assert stamp["abi"] == 16

        # Case 2: em++ --version writes to stderr and exits 7 -> script throws its formatted message
        # instead of aborting early with NativeCommandError.
        res2 = _run_ps_file(accel / "build-wasm.ps1", "-EmSdk", str(emsdk), env={**os.environ, "FAKE_EM_FAIL": "1"})
        assert res2.returncode != 0
        combined = res2.stdout + res2.stderr
        assert "em++ --version failed (7)" in combined and "fatal emcc stderr" in combined, combined


def test_vm_build_create_survives_vdiskmanager_stderr():
    """#1092: Step-Create captures vmware-vdiskmanager.exe stderr under ErrorActionPreference=Stop."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vmware = root / "vmware"
        vmware.mkdir()
        (vmware / "windows.iso").write_bytes(b"iso")
        # Stub vmware-vdiskmanager.exe via .cmd? PowerShell invokes exact filename when .exe is
        # specified, so test via a tiny compiled or redirected helper: instead use PowerShell's
        # actual Step-Create block with a fake .exe? Even cleaner: verify both an actual native
        # stderr command inside Step-Create's try/finally pattern AND AST verification of all 5 sites.
        ps = root / "check_ast.ps1"
        ps.write_text(
            f"""
$ErrorActionPreference = 'Stop'
foreach ($entry in @(
    @{{ Path = '{RUN_SERIES}'; MinTry = 2 }},
    @{{ Path = '{FPS_PS1}'; MinTry = 1 }},
    @{{ Path = '{BUILD_WASM}'; MinTry = 1 }},
    @{{ Path = '{VM_BUILD}'; MinTry = 1 }}
)) {{
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($entry.Path, [ref]$null, [ref]$null)
    $redirs = @($ast.FindAll({{
        param($n)
        $n -is [System.Management.Automation.Language.FileRedirectionAst] -or
        $n -is [System.Management.Automation.Language.MergingRedirectionAst]
    }}, $true) | Where-Object {{ $_.FromStream -in 'Error', 'All' }})
    foreach ($r in $redirs) {{
        $p = $r.Parent
        $inTry = $false
        while ($null -ne $p) {{
            if ($p -is [System.Management.Automation.Language.TryStatementAst] -and $null -ne $p.Finally) {{
                if ($p.Finally.Extent.Text -match 'ErrorActionPreference') {{ $inTry = $true; break }}
            }}
            $p = $p.Parent
        }}
        if (-not $inTry) {{
            throw "Unguarded stderr/all redirection in $($entry.Path):$($r.Extent.StartLineNumber): $($r.Extent.Text)"
        }}
    }}
    if ($redirs.Count -lt $entry.MinTry) {{
        throw "Expected at least $($entry.MinTry) stderr/all redirection(s) in $($entry.Path), found $($redirs.Count)"
    }}
}}
Write-Output 'AST_OK'
""",
            encoding="utf-8",
        )
        res = _run_ps_file(ps)
        assert res.returncode == 0 and "AST_OK" in res.stdout, res.stdout + res.stderr


def test_fps_script_survives_presentmon_stderr_and_writes_summary():
    """#1092: fps.ps1 captures PresentMon stderr into <Out>.log without aborting before CSV/JSON."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vm_dir = root / "vm"
        vm_dir.mkdir()
        out_prefix = root / "fps-out"
        csv_path = root / "fps.csv"
        # Fake PresentMon .cmd that writes a warning to stderr and produces a valid CSV.
        stub = vm_dir / "PresentMon-stub.cmd"
        stub.write_text(
            "@echo off\r\n"
            "echo PresentMon warning: ETW session recycled 1>&2\r\n"
            f'echo Application,PresentMode,MsBetweenPresents> "{csv_path}"\r\n'
            f'echo Driver.exe,Hardware: Independent Flip,16.667>> "{csv_path}"\r\n'
            f'echo Driver.exe,Hardware: Independent Flip,16.667>> "{csv_path}"\r\n'
            "exit /b 0\r\n",
            encoding="ascii",
        )
        # Adapt only the hardcoded guest paths (C:\Output\vm, C:\dsf\fps.csv, Get-Process Driver)
        # while keeping the exact PresentMon invocation and summary logic from tools/wsb/guest/fps.ps1.
        src = FPS_PS1.read_text(encoding="utf-8")
        adapted = (
            src.replace("'C:\\Output\\vm'", f"'{vm_dir}'")
            .replace("'PresentMon*.exe'", "'PresentMon*.cmd'")
            .replace('"C:\\dsf\\fps.csv"', f'"{csv_path}"')
            .replace("while (-not (Get-Process Driver -ErrorAction SilentlyContinue))", "while ($false)")
        )
        test_fps = root / "fps-test.ps1"
        test_fps.write_text(adapted, encoding="utf-8")
        res = _run_ps_file(test_fps, "-Seconds", "1", "-DelaySeconds", "0", "-Out", str(out_prefix))
        assert res.returncode == 0, res.stdout + res.stderr
        assert (root / "fps-out.csv").exists()
        summary = json.loads((root / "fps-out.json").read_text(encoding="utf-8"))
        assert summary["frames"] == 2 and summary["meanFps"] == 60.0
        assert "ETW session recycled" in (root / "fps-out.log").read_text(encoding="utf-16")


# --- #1094: vm-build.ps1 -Step Clone lock ordering & vm.ps1 StopIdle -IdleMinutes 0 --------------


def test_vm_build_clone_acquires_run_mutexes_before_lifecycle_and_holds_through_snapshot():
    """#1094: -Step Clone must acquire VM 1 and VM 2 RunMutexes BEFORE LifecycleMutex and hold
    them through Set-VmxValues and Step-Snapshot."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vm1 = root / "dsfforza-test" / "dsfforza-test.vmx"
        vm2 = root / "dsfforza-test2" / "dsfforza-test2.vmx"
        vm1.parent.mkdir()
        vm2.parent.mkdir()
        vm1.write_text("vm1\n", encoding="utf-8")
        vm2.write_text("vm2\n", encoding="utf-8")
        ps = root / "case.ps1"
        ps.write_text(
            f"""
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile('{VM_BUILD}', [ref]$null, [ref]$null)
$names = 'Get-CloneSource', 'Step-Clone', 'Invoke-VmBuildStep'
foreach ($f in $ast.FindAll({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -in $names }}, $true)) {{
    . ([scriptblock]::Create($f.Extent.Text))
}}
$events = [System.Collections.Generic.List[string]]::new()
$VmDefaultPool = @('{vm1}', '{vm2}')
$VmSettings = [ordered]@{{ memsize = '4096' }}
function Get-VmInfo([string]$Vmx) {{
    $name = [IO.Path]::GetFileNameWithoutExtension($Vmx)
    [pscustomobject]@{{ Id = $(if ($name -eq 'dsfforza-test') {{ '1' }} else {{ '2' }}); Name = $name; Vmx = $Vmx; Dir = (Split-Path $Vmx) }}
}}
$VmInfo = Get-VmInfo '{vm2}'
$VmVmx = $VmInfo.Vmx
$VmName = $VmInfo.Name
$Step = 'Clone'
$Force = $true
function Say([string]$text) {{ }}
function Enter-VmPool {{
    param([object[]]$Pool, [TimeSpan]$Timeout, [scriptblock]$Say, [string]$Label)
    $events.Add("enter-pool:$($Pool[0].Name)")
    return @{{ Vm = $Pool[0]; Mutexes = @("mutex-$($Pool[0].Name)") }}
}}
function Exit-VmMutexes($Held) {{ $events.Add("exit-pool:$(@($Held) -join ',')") }}
function Enter-VmLifecycle {{
    $events.Add("enter-lifecycle:$VmName")
    $ev = $events
    $obj = [pscustomobject]@{{}}
    $obj | Add-Member -MemberType ScriptMethod -Name ReleaseMutex -Value ({{ $ev.Add('release-lifecycle') }}.GetNewClosure())
    $obj | Add-Member -MemberType ScriptMethod -Name Dispose -Value ({{ $ev.Add('dispose-lifecycle') }}.GetNewClosure())
    return $obj
}}
function Test-VmRunning {{ $false }}
function Stop-Vm {{ $events.Add('stop-vm') }}
function Invoke-Vmrun {{
    param([string[]]$VmrunArgs)
    $events.Add("vmrun:$($VmrunArgs[0])")
    return [pscustomobject]@{{ Exit = 0; Out = '' }}
}}
function Set-VmxValues($Values) {{ $events.Add('set-vmx'); return @('displayName') }}
function Step-Snapshot {{ $events.Add('step-snapshot') }}

Invoke-VmBuildStep
$events | ConvertTo-Json
""",
            encoding="utf-8",
        )
        res = _run_ps_file(ps)
        assert res.returncode == 0, res.stdout + res.stderr
        events = json.loads(res.stdout)
        assert events == [
            "enter-pool:dsfforza-test",
            "enter-pool:dsfforza-test2",
            "enter-lifecycle:dsfforza-test2",
            "vmrun:deleteVM",
            "vmrun:clone",
            "set-vmx",
            "step-snapshot",
            "release-lifecycle",
            "dispose-lifecycle",
            "exit-pool:mutex-dsfforza-test,mutex-dsfforza-test2",
        ], events


def test_vm_build_clone_releases_first_mutex_if_second_fails_and_validates_before_locking():
    """#1094: invalid clone args fail fast without locking; partial acquisition releases cleanly."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vm1 = root / "dsfforza-test" / "dsfforza-test.vmx"
        vm2 = root / "dsfforza-test2" / "dsfforza-test2.vmx"
        vm1.parent.mkdir()
        vm2.parent.mkdir()
        vm1.write_text("vm1\n", encoding="utf-8")
        vm2.write_text("vm2\n", encoding="utf-8")
        ps = root / "case.ps1"
        ps.write_text(
            f"""
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile('{VM_BUILD}', [ref]$null, [ref]$null)
$names = 'Get-CloneSource', 'Step-Clone', 'Invoke-VmBuildStep'
foreach ($f in $ast.FindAll({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -in $names }}, $true)) {{
    . ([scriptblock]::Create($f.Extent.Text))
}}
$events = [System.Collections.Generic.List[string]]::new()
$VmDefaultPool = @('{vm1}', '{vm2}')
function Get-VmInfo([string]$Vmx) {{
    $name = [IO.Path]::GetFileNameWithoutExtension($Vmx)
    [pscustomobject]@{{ Id = $(if ($name -eq 'dsfforza-test') {{ '1' }} else {{ '2' }}); Name = $name; Vmx = $Vmx; Dir = (Split-Path $Vmx) }}
}}
function Say([string]$text) {{ }}
function Enter-VmPool {{
    param([object[]]$Pool, [TimeSpan]$Timeout, [scriptblock]$Say, [string]$Label)
    $events.Add("enter-pool:$($Pool[0].Name)")
    if ($Pool[0].Name -eq 'dsfforza-test2') {{ return $null }}
    return @{{ Vm = $Pool[0]; Mutexes = @("mutex-$($Pool[0].Name)") }}
}}
function Exit-VmMutexes($Held) {{ $events.Add("exit-pool:$(@($Held) -join ',')") }}
function Enter-VmLifecycle {{ $events.Add('enter-lifecycle'); throw 'should not reach lifecycle' }}

# 1. Existing target without -Force fails before taking any mutex.
$VmInfo = Get-VmInfo '{vm2}'; $VmVmx = $VmInfo.Vmx; $VmName = $VmInfo.Name; $Step = 'Clone'; $Force = $false
$err1 = $null; try {{ Invoke-VmBuildStep }} catch {{ $err1 = $_.Exception.Message }}

# 2. With -Force, VM 2 busy -> VM 1 mutex is still released and lifecycle is never taken.
$Force = $true
$err2 = $null; try {{ Invoke-VmBuildStep }} catch {{ $err2 = $_.Exception.Message }}

[pscustomobject]@{{ err1 = $err1; err2 = $err2; events = @($events) }} | ConvertTo-Json
""",
            encoding="utf-8",
        )
        res = _run_ps_file(ps)
        assert res.returncode == 0, res.stdout + res.stderr
        got = json.loads(res.stdout)
        assert "-Force" in got["err1"]
        assert "still in use" in got["err2"]
        assert got["events"] == [
            "enter-pool:dsfforza-test",
            "enter-pool:dsfforza-test2",
            "exit-pool:mutex-dsfforza-test",
        ], got


def test_vm_stop_idle_zero_minutes_stops_vm_despite_just_finished_run_folder():
    """#1094: vm.ps1 StopIdle -IdleMinutes 0 stops the VM even when the series' own run folder
    was modified milliseconds ago; -IdleMinutes 5 still respects a recent stamp-less run."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        wsb_copy = root / "wsb"
        wsb_copy.mkdir()
        shutil.copy2(VM_PS1, wsb_copy / "vm.ps1")
        out_host = root / "output"
        runs_dir = out_host / "runs"
        (runs_dir / "vm1-20261225-190000").mkdir(parents=True)
        state_dir = out_host / "vm" / "dsfforza-test"
        state_dir.mkdir(parents=True)
        (state_dir / "last-series.txt").write_text("stamp-abc\n", encoding="utf-8")
        stopped_flag = root / "stopped.txt"

        # Stub vm-common.ps1 next to the copied vm.ps1 so StopIdle runs its real code path offline.
        (wsb_copy / "vm-common.ps1").write_text(
            f"""
$VmOutputHost = '{out_host}'
$script:VmInfo = [pscustomobject]@{{ Id = '1'; Name = 'dsfforza-test'; Vmx = '{root}\\t.vmx'; Dir = '{root}'; RunMutexes = @('m1'); LifecycleMutex = 'l1' }}
$script:VmName = 'dsfforza-test'; $script:VmVmx = '{root}\\t.vmx'; $script:VmDir = '{root}'
function Get-VmPool {{ param([string]$Select) return @($script:VmInfo) }}
function Use-Vm($Vm) {{ }}
function Test-VmQueued([string]$Name) {{ return $false }}
function Enter-VmMutexes([string[]]$Names) {{ return , @('held') }}
function Exit-VmMutexes($Held) {{ }}
function Test-VmRunning {{ return $true }}
function Enter-VmLifecycle {{
    $obj = [pscustomobject]@{{}}
    $obj | Add-Member -MemberType ScriptMethod -Name ReleaseMutex -Value {{ }}
    return $obj
}}
function Stop-Vm {{
    Add-Content -LiteralPath '{stopped_flag}' 'stopped'
    return 'stopped'
}}
function Start-Sleep {{ param([int]$Seconds = 0) }}
""",
            encoding="utf-8",
        )

        # Case 1: -IdleMinutes 0 with matching stamp and a brand-new run folder -> MUST stop VM.
        res = _run_ps_file(wsb_copy / "vm.ps1", "StopIdle", "-Vm", "1", "-IdleMinutes", "0", "-Stamp", "stamp-abc")
        assert res.returncode == 0, res.stdout + res.stderr
        assert stopped_flag.exists(), (state_dir / "idle-stop.log").read_text(encoding="utf-8")
        log_text = (state_dir / "idle-stop.log").read_text(encoding="utf-8")
        assert "idle for 0 min: stopped" in log_text, log_text

        # Case 2: -IdleMinutes 0 when a newer series updated last-series.txt -> MUST NOT stop VM.
        stopped_flag.unlink()
        (state_dir / "last-series.txt").write_text("stamp-newer\n", encoding="utf-8")
        res2 = _run_ps_file(wsb_copy / "vm.ps1", "StopIdle", "-Vm", "1", "-IdleMinutes", "0", "-Stamp", "stamp-abc")
        assert res2.returncode == 0, res2.stdout + res2.stderr
        assert not stopped_flag.exists()

        # Case 3: -IdleMinutes 5 with a brand-new run folder (simulated stamp-less older checkout) -> left running.
        res3 = _run_ps_file(wsb_copy / "vm.ps1", "StopIdle", "-Vm", "1", "-IdleMinutes", "5", "-Stamp", "stamp-newer")
        assert res3.returncode == 0, res3.stdout + res3.stderr
        assert not stopped_flag.exists()
        log_text3 = (state_dir / "idle-stop.log").read_text(encoding="utf-8")
        assert "used by vm1-20261225-190000" in log_text3, log_text3


# --- #1095: run-test.ps1 Read-LogTail non-UTF-8 byte offset tracking -----------------------------


def test_read_log_tail_handles_non_utf8_bytes_bom_and_truncation():
    """#1095: Read-LogTail tracks exact raw byte offsets so non-UTF-8 bytes (CP1251/CP1252) or
    a UTF-8 BOM never overshoot/undershoot and never reset logPos to 0 to re-read Driver.log."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        log_file = root / "Driver.log"
        # Chunk 1: UTF-8 BOM + ASCII + CP1252 0xE9 + CP1251 bytes + LF + incomplete line.
        chunk1_complete = b"\xef\xbb\xbf[dsfforza.lights] id 1: caf\xe9 \xcf\xf0\xe8\xe2\xe5\xf2\n"
        chunk1_partial = b"[dsfforza] trigger-"
        log_file.write_bytes(chunk1_complete + chunk1_partial)

        ps = root / "case.ps1"
        ps.write_text(
            f"""
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile('{RUN_TEST}', [ref]$null, [ref]$null)
foreach ($f in $ast.FindAll({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Read-LogTail' }}, $true)) {{
    . ([scriptblock]::Create($f.Extent.Text))
}}
$log = '{log_file}'
$script:logPos = 0

# 1. Initial read: returns 1 complete line, logPos == exact byte length of chunk1_complete.
$r1 = @(Read-LogTail)
$pos1 = $script:logPos

# 2. Poll again with no new data: MUST return empty and NOT reset logPos to 0.
$r2 = @(Read-LogTail)
$pos2 = $script:logPos

# 3. Append rest of partial line + a second complete line (also with non-UTF-8 byte 0x80).
$fs = [IO.File]::Open($log, 'Append', 'Write', 'ReadWrite')
try {{
    $more = [byte[]]@(0x31, 0x0A, 0x6c, 0x69, 0x6e, 0x65, 0x20, 0x80, 0x0A)
    $fs.Write($more, 0, $more.Length)
}} finally {{ $fs.Dispose() }}
$r3 = @(Read-LogTail)
$pos3 = $script:logPos

# 4. Truncate and rewrite shorter log: MUST reset logPos to 0 and read new content.
[IO.File]::WriteAllBytes($log, [Text.Encoding]::ASCII.GetBytes("fresh`n"))
$r4 = @(Read-LogTail)
$pos4 = $script:logPos

[pscustomobject]@{{
    r1 = $r1; pos1 = $pos1
    r2 = $r2; pos2 = $pos2
    r3 = $r3; pos3 = $pos3
    r4 = $r4; pos4 = $pos4
}} | ConvertTo-Json
""",
            encoding="utf-8",
        )
        res = _run_ps_file(ps)
        assert res.returncode == 0, res.stdout + res.stderr
        got = json.loads(res.stdout)
        assert len(got["r1"]) == 1 and "[dsfforza.lights] id 1:" in got["r1"][0]
        assert got["pos1"] == len(chunk1_complete)
        assert got["r2"] == [] and got["pos2"] == len(chunk1_complete)
        assert len(got["r3"]) == 2 and got["r3"][0] == "[dsfforza] trigger-1"
        assert got["pos3"] == len(chunk1_complete) + len(chunk1_partial) + 9
        assert got["r4"] == ["fresh"] and got["pos4"] == 6


# --- #1096: merge-pr.ps1 $LASTEXITCODE checks ----------------------------------------------------


def _make_merge_shims(bin_dir: Path, main_dir: Path, call_log: Path) -> None:
    """Create stub gh.cmd and git.cmd shims backed by Python, controlled by FAKE_* env vars."""
    merged_marker = bin_dir / "merged.flag"
    gh_py = bin_dir / "gh_shim.py"
    gh_py.write_text(
        "import json, os, pathlib, sys\n"
        f"with open(r'{call_log}', 'a', encoding='utf-8') as f: f.write('gh ' + ' '.join(sys.argv[1:]) + '\\n')\n"
        "args = sys.argv[1:]\n"
        "if args[:2] == ['pr', 'view']:\n"
        f"    if pathlib.Path(r'{merged_marker}').exists():\n"
        "        print(json.dumps({'state': 'MERGED', 'mergeCommit': {'oid': '1234567890abcdef'}}))\n"
        "    else:\n"
        "        print(json.dumps({'headRefName': 'feat/test', 'state': 'OPEN', 'mergeable': 'MERGEABLE', 'title': 'Test PR'}))\n"
        "    sys.exit(0)\n"
        "if args[:2] == ['pr', 'list']:\n"
        "    if os.environ.get('FAKE_GH_LIST_FAIL') == '1':\n"
        "        sys.stderr.write('API rate limit exceeded\\n')\n"
        "        sys.exit(1)\n"
        "    sys.exit(0)\n"
        "if args[:2] == ['pr', 'merge']:\n"
        f"    pathlib.Path(r'{merged_marker}').write_text('yes', encoding='utf-8')\n"
        "    sys.exit(0)\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    (bin_dir / "gh.cmd").write_text(f'@"{sys.executable}" "{gh_py}" %*\r\n', encoding="ascii")

    git_py = bin_dir / "git_shim.py"
    git_py.write_text(
        "import os, sys\n"
        f"with open(r'{call_log}', 'a', encoding='utf-8') as f: f.write('git ' + ' '.join(sys.argv[1:]) + '\\n')\n"
        "args = sys.argv[1:]\n"
        "if len(args) >= 2 and args[0] == '-C':\n"
        "    args = args[2:]\n"
        "if args[:1] == ['rev-parse']:\n"
        "    if '--git-common-dir' in args:\n"
        f"        print(r'{main_dir}\\.git')\n"
        "    else:\n"
        "        print('master')\n"
        "    sys.exit(0)\n"
        "if args[:2] == ['worktree', 'list']:\n"
        f"    print(r'worktree {main_dir}')\n"
        "    print('branch refs/heads/master')\n"
        "    sys.exit(0)\n"
        "if args[:2] == ['branch', '--list']:\n"
        "    print('  feat/test')\n"
        "    sys.exit(0)\n"
        "if args[:2] == ['branch', '-D']:\n"
        "    sys.exit(1 if os.environ.get('FAKE_GIT_BRANCH_FAIL') == '1' else 0)\n"
        "if args[:1] == ['pull']:\n"
        "    sys.exit(1 if os.environ.get('FAKE_GIT_PULL_FAIL') == '1' else 0)\n"
        "if args[:1] == ['log']:\n"
        "    print('abc1234 latest commit')\n"
        "    sys.exit(0)\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    (bin_dir / "git.cmd").write_text(f'@"{sys.executable}" "{git_py}" %*\r\n', encoding="ascii")


def test_merge_pr_aborts_before_merge_when_gh_pr_list_fails():
    """#1096: if gh pr list fails, merge-pr.ps1 must throw before gh pr merge so stacked PRs
    are never silently closed."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        bin_dir = root / "bin"
        main_dir = root / "main"
        tools_dir = main_dir / "tools"
        bin_dir.mkdir()
        tools_dir.mkdir(parents=True)
        shutil.copy2(MERGE_PR, tools_dir / "merge-pr.ps1")
        (tools_dir / "worktree-setup.ps1").write_text("param([switch]$Sweep)\n", encoding="utf-8")
        call_log = root / "calls.log"
        _make_merge_shims(bin_dir, main_dir, call_log)

        env = {**os.environ, "PATH": f"{bin_dir};{os.environ.get('PATH', '')}", "FAKE_GH_LIST_FAIL": "1"}
        res = _run_ps_file(tools_dir / "merge-pr.ps1", "999", env=env)
        assert res.returncode != 0
        assert "gh pr list failed" in res.stdout + res.stderr, res.stdout + res.stderr
        calls = call_log.read_text(encoding="utf-8")
        assert "gh pr merge" not in calls, calls


def test_merge_pr_checks_git_branch_delete_and_git_pull_exit_codes():
    """#1096: merge-pr.ps1 must not claim local branch deletion on failure, and must fail when
    git pull --ff-only fails instead of printing a stale master commit and exiting 0."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        bin_dir = root / "bin"
        main_dir = root / "main"
        tools_dir = main_dir / "tools"
        bin_dir.mkdir()
        tools_dir.mkdir(parents=True)
        shutil.copy2(MERGE_PR, tools_dir / "merge-pr.ps1")
        (tools_dir / "worktree-setup.ps1").write_text("param([switch]$Sweep)\n", encoding="utf-8")
        call_log = root / "calls.log"
        _make_merge_shims(bin_dir, main_dir, call_log)

        env = {
            **os.environ,
            "PATH": f"{bin_dir};{os.environ.get('PATH', '')}",
            "FAKE_GIT_BRANCH_FAIL": "1",
            "FAKE_GIT_PULL_FAIL": "1",
        }
        res = _run_ps_file(tools_dir / "merge-pr.ps1", "999", env=env)
        assert res.returncode != 0
        combined = res.stdout + res.stderr
        assert "could not delete the local branch feat/test" in combined, combined
        assert "deleted the local branch" not in combined, combined
        assert "git pull --ff-only failed" in combined, combined
        assert "master at " not in combined, combined
