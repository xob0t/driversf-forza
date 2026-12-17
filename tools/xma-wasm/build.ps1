# Reproducible Windows entry point for building out/xma-wasm/xma_wasm.{mjs,wasm}.
#
# Runs tools/xma-wasm/build.sh under Git Bash using the worktree's out/emsdk (Emscripten 5.0.3)
# or an existing $env:EMSDK installation. Never modifies the main checkout or global user env.
#
# Usage:
#   .\tools\xma-wasm\build.ps1 [-Jobs 4] [-Clean]
[CmdletBinding()]
param(
    [int]$Jobs = 4,
    [switch]$Clean
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = (Resolve-Path (Join-Path $ScriptDir "..\..")).Path
$OutDir = Join-Path $RepoRoot "out\xma-wasm"

if ($Clean) {
    $BuildDir = Join-Path $OutDir "build-ffmpeg"
    if (Test-Path $BuildDir) {
        Remove-Item -Recurse -Force $BuildDir
    }
    foreach ($f in @("xma_wasm.mjs", "xma_wasm.wasm")) {
        $p = Join-Path $OutDir $f
        if (Test-Path $p) { Remove-Item -Force $p }
    }
}

$BashCandidates = @(
    "C:\Program Files\Git\bin\bash.exe",
    "C:\Program Files\Git\usr\bin\bash.exe"
)
$BashExe = $BashCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $BashExe) {
    $cmd = Get-Command bash.exe -ErrorAction SilentlyContinue
    if ($cmd) { $BashExe = $cmd.Source }
}
if (-not $BashExe) {
    throw "Git Bash (bash.exe) not found. Install Git for Windows or run tools/xma-wasm/build.sh in a POSIX shell."
}

$EmsdkDir = if ($env:EMSDK) { $env:EMSDK } else { Join-Path $RepoRoot "out\emsdk" }
if (-not (Test-Path (Join-Path $EmsdkDir "emsdk_env.sh"))) {
    throw "Emscripten SDK not found at '$EmsdkDir'. Install emsdk 5.0.3 into out\emsdk first (see tools/xma-wasm/README.md)."
}

# Convert Windows paths to POSIX paths for Git Bash
function ConvertTo-PosixPath([string]$WinPath) {
    $p = $WinPath -replace "\\", "/"
    if ($p -match "^([A-Za-z]):/(.*)$") {
        return "/$($Matches[1].ToLower())/$($Matches[2])"
    }
    return $p
}

$BuildShPosix = ConvertTo-PosixPath (Join-Path $ScriptDir "build.sh")
$EmsdkPosix = ConvertTo-PosixPath $EmsdkDir

# Run at Idle/BelowNormal priority to avoid starving the desktop or VM runs
$env:JOBS = "$Jobs"
$env:EMSDK = $EmsdkPosix

Write-Host "Building XMA WASM decoder via $BashExe (EMSDK=$EmsdkPosix, JOBS=$Jobs)..."
& $BashExe -lc "bash '$BuildShPosix'"
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}
