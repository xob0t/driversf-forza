<#
.SYNOPSIS
Builds out\accel\dsff_accel.dll (x64, MSVC 2022).

.DESCRIPTION
Compiles tools\accel\src\*.cpp into one x64 DLL with static CRT (/MT),
strict IEEE-754 floating-point semantics (/fp:precise), and /Brepro for
reproducible builds. Runs the compiler at Idle priority.
#>
[CmdletBinding()]
param(
    [string]$VcVars = 'C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat',
    [switch]$DebugBuild
)

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$src = Join-Path $PSScriptRoot 'src'
$out = Join-Path $repo 'out\accel'
$obj = Join-Path $out 'obj'
if (-not (Test-Path -LiteralPath $VcVars)) {
    $vswhere = 'C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe'
    if (Test-Path $vswhere) {
        $vs = & $vswhere -latest -products * -property installationPath
        $VcVars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
    }
    if (-not (Test-Path -LiteralPath $VcVars)) { throw "vcvars64.bat not found: $VcVars" }
}
New-Item -ItemType Directory -Force -Path $out, $obj | Out-Null

$allSrc = Get-ChildItem -LiteralPath $src -Filter *.cpp | Sort-Object Name
$baseSources = $allSrc | Where-Object { $_.BaseName -notlike '*_avx2' } | ForEach-Object { '"' + $_.FullName + '"' }
$avx2Sources = $allSrc | Where-Object { $_.BaseName -like '*_avx2' } | ForEach-Object { '"' + $_.FullName + '"' }
$opt = if ($DebugBuild) { '/Od /Zi' } else { '/O2 /Oi /Ot /GL /Gw /fp:precise' }
$linkOpt = if ($DebugBuild) { '' } else { '/LTCG /OPT:REF /OPT:ICF' }
$clBase = "cl /nologo /c /std:c++17 /EHsc- /GR- /MT /W3 /Brepro $opt /DWIN32 /DNDEBUG /Fo`"$obj\\`" " + ($baseSources -join ' ')
$clAvx2 = if ($avx2Sources) { " && cl /nologo /c /std:c++17 /EHsc- /GR- /MT /W3 /Brepro $opt /arch:AVX2 /DWIN32 /DNDEBUG /Fo`"$obj\\`" " + ($avx2Sources -join ' ') } else { '' }
$objs = $allSrc | ForEach-Object { '"' + (Join-Path $obj ($_.BaseName + '.obj')) + '"' }
$link = "link /nologo /DLL /Brepro /MACHINE:X64 /INCREMENTAL:NO $linkOpt /OUT:`"$out\dsff_accel.dll`" /DEBUG:NONE " + ($objs -join ' ')
$cmd = "`"$VcVars`" >nul 2>nul && $clBase$clAvx2 && $link"

$self = [Diagnostics.Process]::GetCurrentProcess()
$saved = $self.PriorityClass
try {
    $self.PriorityClass = 'Idle'
    Get-ChildItem -LiteralPath $obj -Filter *.obj | Remove-Item -Force
    cmd /c $cmd
    if ($LASTEXITCODE -ne 0) { throw "build failed ($LASTEXITCODE)" }
} finally {
    $self.PriorityClass = $saved
}
$dll = Get-Item -LiteralPath (Join-Path $out 'dsff_accel.dll')
$hash = (Get-FileHash -LiteralPath $dll.FullName -Algorithm SHA256).Hash

# Write dsff_accel.build.json matching install.accel_sources_digest() (CRLF -> LF, NUL-separated).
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
    $allEntries = @($srcEntries) + @([PSCustomObject]@{ Rel = 'build.ps1'; Path = (Join-Path $PSScriptRoot 'build.ps1') })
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
$stamp = [ordered]@{ sources = $sourcesDigest; sha256 = $hash; abi = $abi }
[IO.File]::WriteAllText((Join-Path $out 'dsff_accel.build.json'), ($stamp | ConvertTo-Json) + "`n", $utf8)
Write-Host ("built {0} ({1} bytes, SHA-256 {2})" -f $dll.FullName, $dll.Length, $hash)
