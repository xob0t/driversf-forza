# Build the x64 offscreen D3D9 renderer with MSVC and the Windows SDK.
[CmdletBinding()]
param([switch]$Test, [string]$VcVars)

$ErrorActionPreference = 'Stop'
$installer = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer'
if (-not $VcVars) {
    $vswhere = Join-Path $installer 'vswhere.exe'
    $vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if (-not $vs) { throw 'Install the MSVC x64 build tools and Windows SDK.' }
    $VcVars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
}
$out = Join-Path (Resolve-Path "$PSScriptRoot\..\..").Path 'out\headless'
New-Item -ItemType Directory -Force -Path $out | Out-Null
$build = "call `"$VcVars`" >nul && cl /nologo /std:c++20 /EHsc /MT /W4 /WX /O2 /Brepro /Fe:render.exe `"$PSScriptRoot\renderer.cpp`" d3d9.lib user32.lib"
if ($Test) {
    $build += " && uv run python `"$PSScriptRoot\selftest.py`""
}
$self = [Diagnostics.Process]::GetCurrentProcess()
$saved = $self.PriorityClass
$oldPath = $env:PATH
Push-Location $out
try {
    $env:PATH = "$installer;$oldPath"
    $self.PriorityClass = 'Idle'
    cmd.exe /d /c $build
    if ($LASTEXITCODE -ne 0) { throw "Headless renderer build or test failed ($LASTEXITCODE)" }
} finally {
    Pop-Location
    $env:PATH = $oldPath
    $self.PriorityClass = $saved
}
Write-Host "Built $out\render.exe"
