"""tools/wsb/run-series.ps1 offline argument checks (reader limits, VM save carryover).

uv run python -m tests run_series
"""

from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

from dsfforza import REPO

SCRIPT = REPO / "tools" / "wsb" / "run-series.ps1"
GARAGE_TESTS = REPO / "tools" / "asi" / "test" / "garage-tests.ps1"


def _run_series(archive: Path, *extra: str, vm_flag: bool = True) -> subprocess.CompletedProcess:
    # -VmId names no VM: should the check let the archive through, the series fails at the
    # pool instead of taking one of this PC's test VMs.
    args = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(SCRIPT),
        "-Archives",
        str(archive.relative_to(REPO)),
        *(("-Vm",) if vm_flag else ()),
        "-VmId",
        "no-such-vm",
        "-GamePath",
        str(archive.parent),
        *extra,
    ]
    return subprocess.run(args, check=False, capture_output=True, text=True, timeout=120)  # fmt: skip


def _archive(folder: Path, entries: int) -> Path:
    path = folder / "dngvehicles.sp"
    path.write_bytes(b"CHNK" + struct.pack("<III", 16, entries, 3))
    return path


def test_archive_past_the_vanilla_reader_needs_asi():
    (REPO / "out").mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="test-run-series-", dir=REPO / "out"))
    try:
        result = _run_series(_archive(folder, 1101))
        assert result.returncode != 0
        assert "1101 root entries" in result.stdout + result.stderr, result.stdout + result.stderr
        # -NoAsi (and an archive the vanilla reader takes) pass the check and reach the VM pool,
        # both with -Vm and when neither -Vm nor -OnHost is given (VM is the default).
        for archive, extra, vm_flag in (
            (_archive(folder, 1101), ("-NoAsi",), True),
            (_archive(folder, 1100), (), True),
            (_archive(folder, 1100), (), False),
        ):
            result = _run_series(archive, *extra, vm_flag=vm_flag)
            assert result.returncode != 0
            output = result.stdout + result.stderr
            assert "root entries" not in output and "no-such-vm" in output, output
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_save_carryover_argument_guards():
    (REPO / "out").mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="test-run-series-save-", dir=REPO / "out"))
    try:
        archive = _archive(folder, 1100)
        empty_dir = folder / "empty"
        empty_dir.mkdir()
        valid_save = folder / "save-in"
        valid_save.mkdir()
        (valid_save / "autosave.dat").write_bytes(b"\x00" * 16)
        save_out = folder / "save-out"

        # -SaveIn / -SaveOut are refused with -OnHost.
        for extra in (("-OnHost", "-SaveIn", str(valid_save)), ("-OnHost", "-SaveOut", str(save_out))):
            res = _run_series(archive, *extra, vm_flag=False)
            assert res.returncode != 0
            out = res.stdout + res.stderr
            assert "for -Vm only" in out, out

        # Missing folder or missing autosave.dat in -SaveIn fails before touching the VM pool.
        res = _run_series(archive, "-SaveIn", str(folder / "missing"))
        assert res.returncode != 0
        assert "no folder" in res.stdout + res.stderr, res.stdout + res.stderr

        res = _run_series(archive, "-SaveIn", str(empty_dir))
        assert res.returncode != 0
        assert "no autosave.dat" in res.stdout + res.stderr, res.stdout + res.stderr

        # -SaveOut inside the host Driver profile is refused.
        docs = subprocess.check_output(
            ["powershell.exe", "-NoProfile", "-Command", "[Environment]::GetFolderPath('MyDocuments')"],
            text=True,
            timeout=30,
        ).strip()
        host_profile = Path(docs) / "Ubisoft" / "Driver San Francisco" / "reloaded" / "savegames"
        res = _run_series(archive, "-SaveOut", str(host_profile))
        assert res.returncode != 0
        assert "host Driver profile" in res.stdout + res.stderr, res.stdout + res.stderr

        # Valid -SaveIn and -SaveOut pass validation and reach the VM pool.
        res = _run_series(archive, "-SaveIn", str(valid_save), "-SaveOut", str(save_out))
        assert res.returncode != 0
        assert "no-such-vm" in res.stdout + res.stderr, res.stdout + res.stderr
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_garage_tests_requires_savedir_for_vm_vanilla():
    args = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(GARAGE_TESTS),
        "-Only",
        "vanilla",
        "-Vm",
    ]
    res = subprocess.run(args, check=False, capture_output=True, text=True, timeout=60)
    assert res.returncode != 0
    assert "-SaveDir" in res.stdout + res.stderr, res.stdout + res.stderr


def test_wait_ram_gate_survives_uv_stderr_under_stop():
    """#1092: uv writing to stderr must not abort Wait-RamGate under ErrorActionPreference=Stop."""
    with tempfile.TemporaryDirectory() as tmp:
        bin_dir = Path(tmp) / "bin"
        bin_dir.mkdir()
        uv_cmd = bin_dir / "uv.cmd"
        # Fake uv that prints progress to stderr before printing the gate line on stdout.
        uv_cmd.write_text(
            '@echo off\r\necho Installed 1 package in 2ms 1>&2\r\nif "%FAKE_UV_MODE%"=="fail" exit /b 2\r\n'
            "echo 20.0 GB available; ok\r\nexit /b 0\r\n",
            encoding="ascii",
        )
        ps = Path(tmp) / "case.ps1"
        ps.write_text(
            f"""
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile('{SCRIPT}', [ref]$null, [ref]$null)
foreach ($f in $ast.FindAll({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Wait-RamGate' }}, $true)) {{
    . ([scriptblock]::Create($f.Extent.Text))
}}
$env:PATH = '{bin_dir};' + $env:PATH
$repo = '{REPO}'
$RamGateSeconds = 30
function Enter-RamHold {{ 'ram-1-1.json' }}
$env:FAKE_UV_MODE = 'ok'
$okLine = Wait-RamGate
$env:FAKE_UV_MODE = 'fail'
$failLine = Wait-RamGate
Write-Output "OK=$okLine"
Write-Output "FAIL=$failLine"
Write-Output "PREF=$ErrorActionPreference"
""",
            encoding="utf-8",
        )
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps)],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert res.returncode == 0, res.stdout + res.stderr
        lines = dict(line.split("=", 1) for line in res.stdout.strip().splitlines() if "=" in line)
        assert "passed after" in lines["OK"] and "20.0 GB available; ok" in lines["OK"], lines
        assert "failed (exit 2); going on" in lines["FAIL"], lines
        assert lines["PREF"] == "Stop", lines


def test_enter_and_exit_pool_hold_exclude_prior_runs_and_cleanup():
    """#1093: Enter-PoolHold records existing recent run folders in `ignore` so archive 2's CPU
    hold survives archive 1's finished folder, and Exit-PoolHold deletes the CPU hold on exit."""
    import json

    from dsfforza.build import jobpool

    with tempfile.TemporaryDirectory() as tmp:
        pool_dir = Path(tmp) / "pool"
        output_dir = Path(tmp) / "wsb"
        prior = output_dir / "runs" / "vm1-20261225-190000"
        prior.mkdir(parents=True)
        (prior / "result.json").write_text('{"stage": "finished"}', encoding="utf-8")
        (prior / "cpu-gate.txt").write_text("passed\n", encoding="utf-8")

        ps = Path(tmp) / "case.ps1"
        ps.write_text(
            f"""
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile('{SCRIPT}', [ref]$null, [ref]$null)
$names = 'Enter-PoolHold', 'Exit-PoolHold'
foreach ($f in $ast.FindAll({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -in $names }}, $true)) {{
    . ([scriptblock]::Create($f.Extent.Text))
}}
$env:DSFFORZA_POOL = '{pool_dir}'
$outputHost = '{output_dir}'
$Vm = $true
$VmSettings = @{{ numvcpus = '4' }}
$vmTarget = [pscustomobject]@{{ Id = '1' }}
$CpuGateSeconds = 600
$StorySeconds = 900
$script:cpuHold = $null
$cpus = Enter-PoolHold
$created = $script:cpuHold
$json = Get-Content -LiteralPath $created -Raw
$existsBefore = Test-Path -LiteralPath $created
# Check while this process is alive by invoking python on the same hold file.
Exit-PoolHold
$existsAfter = Test-Path -LiteralPath $created
[pscustomobject]@{{
    cpus = $cpus
    existsBefore = $existsBefore
    existsAfter = $existsAfter
    hold = ($json | ConvertFrom-Json)
}} | ConvertTo-Json -Depth 4
""",
            encoding="utf-8",
        )
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps)],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert res.returncode == 0, res.stdout + res.stderr
        got = json.loads(res.stdout)
        assert got["cpus"] == 4
        assert got["existsBefore"] is True
        assert got["existsAfter"] is False
        assert got["hold"]["prefix"] == "vm1-"
        assert got["hold"]["ignore"] == ["vm1-20261225-190000"]

        # Verify jobpool.holds() keeps the hold alive against the prior run folder when written
        # with our own live PID.
        hold_data = dict(got["hold"])
        hold_data["pid"] = __import__("os").getpid()
        hold_file = pool_dir / "holds" / "series-live.json"
        hold_file.write_text(json.dumps(hold_data), encoding="utf-8")
        assert jobpool.capacity(pool_dir, 8) == 4 and hold_file.exists()
