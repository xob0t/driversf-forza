<#
.SYNOPSIS
Builds out\accel\dsff_accel.so (wasm32 Emscripten SIDE_MODULE for Pyodide).

.DESCRIPTION
Compiles tools\accel\src\*.cpp with Emscripten (em++) into one wasm32 side module
using strict IEEE-754 floating-point semantics (-fno-fast-math -ffp-contract=off)
matching MSVC /fp:precise. Runs the compiler at Idle priority and writes
out\accel\dsff_accel.wasm.build.json.
#>
[CmdletBinding()]
param(
    [string]$EmSdk = '',
    [switch]$DebugBuild
)

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$src = Join-Path $PSScriptRoot 'src'
$out = Join-Path $repo 'out\accel'
New-Item -ItemType Directory -Force -Path $out | Out-Null

# Locate emsdk_env.bat or an em++ already on PATH.
$emsdkEnv = $null
$searchRoots = @()
if ($EmSdk) { $searchRoots += $EmSdk }
if ($env:EMSDK) { $searchRoots += $env:EMSDK }
$searchRoots += (Join-Path $repo 'out\emsdk')
foreach ($root in $searchRoots) {
    $cand = Join-Path $root 'emsdk_env.bat'
    if (Test-Path -LiteralPath $cand) {
        $emsdkEnv = (Resolve-Path -LiteralPath $cand).Path
        break
    }
}
if (-not $emsdkEnv -and -not (Get-Command em++ -ErrorAction SilentlyContinue)) {
    throw "Emscripten not found. Install emsdk 5.0.3 into out\emsdk or pass -EmSdk <dir>."
}

$sources = Get-ChildItem -LiteralPath $src -Filter *.cpp | Sort-Object Name | ForEach-Object { '"' + $_.FullName + '"' }
$opt = if ($DebugBuild) { '-O0 -g -msimd128 -msse2' } else { '-O3 -flto -fvisibility=hidden -msimd128 -msse2 -mnontrapping-fptoint -mbulk-memory -msign-ext -fno-fast-math -ffp-contract=off -DNDEBUG' }
$soPath = Join-Path $out 'dsff_accel.so'
$flags = "-std=c++17 -fno-exceptions -fno-rtti -fPIC -sSIDE_MODULE=1 -Wall $opt"
$emCmd = "em++ $flags " + ($sources -join ' ') + " -o `"$soPath`""
$verCmd = "em++ --version"
if ($emsdkEnv) {
    $cmd = "call `"$emsdkEnv`" >nul 2>&1 && $emCmd"
    $verFull = "call `"$emsdkEnv`" >nul 2>&1 && $verCmd"
} else {
    $cmd = $emCmd
    $verFull = $verCmd
}

$self = [Diagnostics.Process]::GetCurrentProcess()
$saved = $self.PriorityClass
try {
    $self.PriorityClass = 'Idle'
    # Under PowerShell 5.1 'Stop', 2>&1 turns any stderr line into a terminating NativeCommandError
    # before $LASTEXITCODE is checked.
    $prevErr = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $verOut = (cmd /c $verFull 2>&1) -join "`n"
    } finally { $ErrorActionPreference = $prevErr }
    if ($LASTEXITCODE -ne 0) { throw "em++ --version failed ($LASTEXITCODE): $verOut" }
    cmd /c $cmd
    if ($LASTEXITCODE -ne 0) { throw "WASM build failed ($LASTEXITCODE)" }
} finally {
    $self.PriorityClass = $saved
}

$platform = 'emscripten'
$vm = [regex]::Match($verOut, 'emcc\b[^\r\n]*?\b(\d+)\.(\d+)\.(\d+)\b')
if ($vm.Success) {
    $platform = "emscripten_$($vm.Groups[1].Value)_$($vm.Groups[2].Value)_$($vm.Groups[3].Value)"
}

$so = Get-Item -LiteralPath $soPath
# Avoid Get-FileHash (breaks under powershell.exe 5.1 when invoked from pwsh with PS7's PSModulePath).
$soSha = [Security.Cryptography.SHA256]::Create()
$soStream = [IO.File]::OpenRead($so.FullName)
try {
    $hash = ([BitConverter]::ToString($soSha.ComputeHash($soStream)) -replace '-', '').ToUpperInvariant()
} finally {
    $soStream.Dispose()
    $soSha.Dispose()
}

# Write dsff_accel.wasm.build.json matching _accel.sources_digest(wasm=True) (CRLF -> LF, NUL-separated).
$latin1 = [Text.Encoding]::GetEncoding('iso-8859-1')
$utf8 = New-Object Text.UTF8Encoding $false
$sha = [Security.Cryptography.SHA256]::Create()
try {
    $rootPrefix = $PSScriptRoot.TrimEnd('\', '/') + '\'
    $srcEntries = @(Get-ChildItem -LiteralPath $src -Recurse -File -Force | ForEach-Object {
        $rel = $_.FullName.Substring($rootPrefix.Length) -replace '\\', '/'
        if ($rel.Split('/') | Where-Object { $_.StartsWith('.') }) { return }
        [PSCustomObject]@{ Rel = $rel; Path = $_.FullName }
    })
    [Array]::Sort($srcEntries, [Comparison[object]]{ param($a, $b) [StringComparer]::Ordinal.Compare($a.Rel, $b.Rel) })
    $allEntries = @($srcEntries) + @(
        [PSCustomObject]@{ Rel = 'build-wasm.ps1'; Path = (Join-Path $PSScriptRoot 'build-wasm.ps1') },
        [PSCustomObject]@{ Rel = 'build-wasm.sh'; Path = (Join-Path $PSScriptRoot 'build-wasm.sh') }
    )
    $nul = [byte[]]@(0)
    foreach ($entry in $allEntries) {
        if (-not (Test-Path -LiteralPath $entry.Path)) { continue }
        $nameBytes = $utf8.GetBytes($entry.Rel)
        $sha.TransformBlock($nameBytes, 0, $nameBytes.Length, $null, 0) | Out-Null
        $sha.TransformBlock($nul, 0, 1, $null, 0) | Out-Null
        $rawText = $latin1.GetString([IO.File]::ReadAllBytes($entry.Path)).Replace("`r`n", "`n")
        $dataBytes = $latin1.GetBytes($rawText)
        $sha.TransformBlock($dataBytes, 0, $dataBytes.Length, $null, 0) | Out-Null
        $sha.TransformBlock($nul, 0, 1, $null, 0) | Out-Null
    }
    $sha.TransformFinalBlock([byte[]]@(), 0, 0) | Out-Null
    $sourcesDigest = ([BitConverter]::ToString($sha.Hash) -replace '-', '').ToLowerInvariant()
} finally {
    $sha.Dispose()
}

$abi = $null
$accelHeader = Join-Path $src 'accel.h'
if (Test-Path -LiteralPath $accelHeader) {
    $m = [regex]::Match([IO.File]::ReadAllText($accelHeader), 'DSFF_ACCEL_ABI_VERSION\s*=\s*(\d+)')
    if ($m.Success) { $abi = [int]$m.Groups[1].Value }
}

$stamp = [ordered]@{
    sources  = $sourcesDigest
    sha256   = $hash
    abi      = $abi
    platform = $platform
}
[IO.File]::WriteAllText((Join-Path $out 'dsff_accel.wasm.build.json'), ($stamp | ConvertTo-Json) + "`n", $utf8)
Write-Host ("built {0} ({1} bytes, {2}, SHA-256 {3})" -f $so.FullName, $so.Length, $platform, $hash)
