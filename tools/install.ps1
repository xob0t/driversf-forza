<#
.SYNOPSIS
Installs (or removes) Forza cars in Driver: San Francisco (PC 1.04).

.DESCRIPTION
Thin PowerShell compatibility shim that delegates to Python
(src/dsfforza/build/install_ops.py via uv). For a full build and install, run
`uv run dsff install` (or `install.cmd` in a release).

.EXAMPLE
.\tools\install.ps1 -GamePath '<game folder>' -Build out\build

.EXAMPLE
.\tools\install.ps1 -GamePath '<game folder>' -Status

.EXAMPLE
.\tools\install.ps1 -GamePath '<game folder>' -Uninstall

.EXAMPLE
.\tools\install.ps1 -GamePath '<game folder>' -Migrate
#>
[CmdletBinding(DefaultParameterSetName = 'Install')]
param(
    [Parameter(Mandatory = $true)]
    [Alias('GameDir')]
    [string]$GamePath,

    [Parameter(ParameterSetName = 'Install')]
    [string]$Build,
    [Parameter(ParameterSetName = 'Install')]
    [string]$RosterIds,
    [Parameter(ParameterSetName = 'Install')]
    [switch]$CompressCars,
    [Parameter(ParameterSetName = 'Install')]
    [string]$HookArchive,
    [Parameter(ParameterSetName = 'Install')]
    [string]$AsiLoader,
    [Parameter(ParameterSetName = 'Install')]
    [switch]$Download,
    [Parameter(ParameterSetName = 'Install')]
    [switch]$SkipHook,
    [Parameter(ParameterSetName = 'Install')]
    [Parameter(ParameterSetName = 'Migrate')]
    [string]$AsiPath,
    [Parameter(ParameterSetName = 'Install')]
    [switch]$WriteProfile,
    [Parameter(ParameterSetName = 'Install')]
    [switch]$Force,

    [Parameter(ParameterSetName = 'Uninstall', Mandatory = $true)]
    [switch]$Uninstall,
    [Parameter(ParameterSetName = 'Uninstall')]
    [switch]$KeepBackup,

    [Parameter(ParameterSetName = 'Status', Mandatory = $true)]
    [switch]$Status,

    [Parameter(ParameterSetName = 'Migrate', Mandatory = $true)]
    [switch]$Migrate,

    [Parameter(ParameterSetName = 'Install')]
    [Parameter(ParameterSetName = 'Uninstall')]
    [Parameter(ParameterSetName = 'Migrate')]
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

# Strip PowerShell 7 module paths when Windows PowerShell 5.1 is launched from pwsh via another process.
if ($PSVersionTable.PSEdition -eq 'Desktop' -and $env:PSModulePath) {
    $env:PSModulePath = (@($env:PSModulePath.Split(';') | Where-Object {
        $folder = $_.Trim().TrimEnd('\')
        if (-not $folder -or $folder -match '\\PowerShell\\Modules$') { return $false }
        try { $home7 = [IO.Path]::GetDirectoryName($folder) } catch { return $true }
        -not ($home7 -and [IO.File]::Exists([IO.Path]::Combine($home7, 'pwsh.exe')))
    }) -join ';')
}

$Repo = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))

$uvCmd = Get-Command uv -ErrorAction SilentlyContinue
$uv = if ($uvCmd) { $uvCmd.Source } else { $null }
if (-not $uv -and $env:USERPROFILE) {
    foreach ($dir in @((Join-Path $env:USERPROFILE '.local\bin'), (Join-Path $env:USERPROFILE '.cargo\bin'))) {
        $exe = Join-Path $dir 'uv.exe'
        if ([IO.File]::Exists($exe)) { $uv = $exe; break }
    }
}
if (-not $uv) {
    throw 'uv is needed: install it from https://docs.astral.sh/uv/getting-started/installation/ (winget install astral-sh.uv), open a new PowerShell window and run this again.'
}

function Resolve-ArgPath([string]$Value) {
    $resolved = $PSCmdlet.GetUnresolvedProviderPathFromPSPath($Value)
    if ($resolved.Length -gt 3) { $resolved = $resolved.TrimEnd('\', '/') }
    return $resolved
}

$gameArg = Resolve-ArgPath $GamePath
$pyArgs = @('run', '--project', $Repo, '--frozen', '--no-dev', 'python', '-m', 'dsfforza.build.install_ops')
switch ($PSCmdlet.ParameterSetName) {
    'Status' { $pyArgs += @('status', '--game', $gameArg) }
    'Uninstall' {
        $pyArgs += @('uninstall', '--game', $gameArg)
        if ($KeepBackup) { $pyArgs += '--keep-backup' }
        if ($DryRun) { $pyArgs += '--dry-run' }
    }
    'Migrate' {
        $pyArgs += @('migrate', '--game', $gameArg)
        if ($AsiPath) { $pyArgs += @('--asi', (Resolve-ArgPath $AsiPath)) }
        if ($DryRun) { $pyArgs += '--dry-run' }
    }
    default {
        if (-not $Build) { throw "Pass -Build <folder> to install a finished build, or run 'uv run dsff install' to build and install the cars." }
        $pyArgs += @('install', '--game', $gameArg, '--build', (Resolve-ArgPath $Build))
        if ($AsiPath) { $pyArgs += @('--asi', (Resolve-ArgPath $AsiPath)) }
        if ($HookArchive) { $pyArgs += @('--hook-archive', (Resolve-ArgPath $HookArchive)) }
        if ($AsiLoader) { $pyArgs += @('--asi-loader', (Resolve-ArgPath $AsiLoader)) }
        if ($Download) { $pyArgs += '--download' }
        if ($SkipHook) { $pyArgs += '--skip-hook' }
        if ($WriteProfile) { $pyArgs += '--write-profile' }
        if ($CompressCars) { $pyArgs += '--compress-cars' }
        if ($RosterIds) { $pyArgs += @('--roster-ids', (Resolve-ArgPath $RosterIds)) }
        if ($Force) { $pyArgs += '--force' }
        if ($DryRun) { $pyArgs += '--dry-run' }
    }
}

$ErrorActionPreference = 'Continue'
& $uv @pyArgs
exit $LASTEXITCODE
