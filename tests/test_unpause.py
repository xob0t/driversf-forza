"""run-test.ps1's Resume-PausedWorld (issue #589): after the probe's go, Esc only while the probe's Lua
is silent (a paused world), never while it logs. Offline, about 10 s.

uv run python -m tests unpause
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from dsfforza import REPO

RUN_TEST = REPO / "tools" / "wsb" / "guest" / "run-test.ps1"

# Loads Resume-PausedWorld from run-test.ps1 (not the script: it would start the game) with the game,
# the key press and the shots stubbed. Uses an in-process .NET thread (with a ready signal before
# Resume-PausedWorld starts) rather than Start-Job so child-process startup on a loaded runner cannot
# exceed PauseQuietSeconds (issue #638). In the paused scenario, Tap itself writes the resumed lines
# on Esc, matching the real game and avoiding a race with a second Esc press.
HARNESS = r"""
param($Script, $Tmp, $Scenario)
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Script, [ref]$null, [ref]$null)
$f = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Resume-PausedWorld' }, $true)
. ([scriptblock]::Create($f[0].Extent.Text))
Add-Type -TypeDefinition @'
using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading;

public static class DsfGuest {
    public static int Taps;
    public static long FirstTapMs = -1;
    static string _resumeLog;
    static readonly Stopwatch _clock = new Stopwatch();
    static readonly ManualResetEventSlim _ready = new ManualResetEventSlim(false);
    static readonly ManualResetEventSlim _stop = new ManualResetEventSlim(false);
    static Thread _writer;

    static void Append(string path, string text) {
        var bytes = Encoding.UTF8.GetBytes(text);
        using (var fs = new FileStream(path, FileMode.Append, FileAccess.Write, FileShare.ReadWrite)) {
            fs.Write(bytes, 0, bytes.Length);
        }
    }

    public static void StartClock() { _clock.Restart(); }

    public static void StartRunning(string log) {
        _writer = new Thread(delegate() {
            _ready.Set();
            // The Lua logs well within PauseQuietSeconds, past the quiet window, then sees the go.
            for (int i = 0; i < 9; i++) {
                if (_stop.Wait(600)) return;
                Append(log, "[Lua] [dsfforza] zap level 1, inZap true\r\n");
            }
            Append(log, "[Lua] [dsfforza] harness go after 12 ticks (zap level 1)\r\n");
        });
        _writer.IsBackground = true;
        _writer.Start();
        _ready.Wait();
    }

    public static void SetPaused(string log) { _resumeLog = log; }

    public static void StopWriter() {
        _stop.Set();
        if (_writer != null) _writer.Join();
    }

    public static void Tap(IntPtr w, byte vk, byte scan) {
        if (vk != 0x1B) return;
        Taps++;
        if (FirstTapMs < 0) FirstTapMs = _clock.ElapsedMilliseconds;
        // Paused: silent until Esc unpauses the world, then the probe resumes and sees the go.
        if (_resumeLog != null && Taps == 1) {
            Append(_resumeLog, "[Lua] [dsfforza] zap level 1, inZap true\r\n[Lua] [dsfforza] harness go after 30 ticks (zap level 1)\r\n");
        }
    }
}
'@
function Save-Shot($Name) { }
function Get-GameWindow { [IntPtr]::Zero }
function Note($m) { "note: $m" }
$driver = [pscustomobject]@{ HasExited = $false } | Add-Member -MemberType ScriptMethod -Name Refresh -Value { } -PassThru
$RunPath = $Tmp; $PauseQuietSeconds = 3; $result = @{}
$log = Join-Path $Tmp 'Driver.log'
Set-Content $log '[Lua] [dsfforza] zap level 3, inZap true'
if ($Scenario -eq 'running') {
    [DsfGuest]::StartRunning($log)
} else {
    [DsfGuest]::SetPaused($log)
}
[DsfGuest]::StartClock()
try {
    Resume-PausedWorld
} finally {
    [DsfGuest]::StopWriter()
}
"first_tap_ms $([DsfGuest]::FirstTapMs)"
"taps $([DsfGuest]::Taps) unpause $($result.unpause)"
"""


def _run(scenario: str) -> list[str]:
    (REPO / "out").mkdir(exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="test-unpause-", dir=REPO / "out"))
    try:
        script = tmp / "unpause.ps1"
        script.write_text(HARNESS)
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
             "-Script", str(RUN_TEST), "-Tmp", str(tmp), "-Scenario", scenario],
            check=False, capture_output=True, text=True, timeout=120,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout.splitlines()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_no_esc_while_the_probe_logs():
    lines = _run("running")
    assert lines[-1] == "taps 0 unpause ", lines


def test_esc_once_when_the_probe_is_silent():
    lines = _run("paused")
    assert lines[-1] == "taps 1 unpause 1", lines
    first_tap_ms = int(lines[-2].removeprefix("first_tap_ms "))
    assert first_tap_ms >= 3000, lines
    assert any("Esc (1)" in line for line in lines) and any("goes on after 1 Esc" in line for line in lines), lines
