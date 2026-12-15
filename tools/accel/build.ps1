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

$sources = Get-ChildItem -LiteralPath $src -Filter *.cpp | Sort-Object Name | ForEach-Object { '"' + $_.FullName + '"' }
$opt = if ($DebugBuild) { '/Od /Zi' } else { '/O2 /Oi /Ot /fp:precise' }
$cl = "cl /nologo /c /std:c++17 /EHsc- /GR- /MT /W3 /Brepro $opt /DWIN32 /DNDEBUG /Fo`"$obj\\`" " + ($sources -join ' ')
$objs = Get-ChildItem -LiteralPath $src -Filter *.cpp | Sort-Object Name | ForEach-Object { '"' + (Join-Path $obj ($_.BaseName + '.obj')) + '"' }
$link = "link /nologo /DLL /Brepro /MACHINE:X64 /INCREMENTAL:NO /OUT:`"$out\dsff_accel.dll`" /DEBUG:NONE " + ($objs -join ' ')
$cmd = "`"$VcVars`" >nul 2>nul && $cl && $link"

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
Write-Host ("built {0} ({1} bytes, SHA-256 {2})" -f $dll.FullName, $dll.Length, $hash)
