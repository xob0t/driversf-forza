<#
.SYNOPSIS
Links a git worktree to the main checkout's untracked inputs: the Forza disc
images (assets\), the vanilla game copy (out\vanilla), the extraction cache
(out\cache), the downloaded tools (out\tools-dl: vgmstream for the Forza
engine sound) and the reference downloads (_ref). Then it writes the derived
game data the tools read (out\lua-src\...\vehiclestats.lua, out\db\*.slt)
with `uv run dsff game_data prepare` (uv makes the worktree's .venv). Run once
in a new worktree:

    .\tools\worktree-setup.ps1

The shared inputs use junctions. For cache-only builds, setup first copies
missing FM4 and FH1 emblem XDS files from the main checkout's out\db.
out\lua-src and out\db are not linked: prepare writes them, so each worktree
gets its own (a few MB) and a `prepare --force` in one worktree can't change
another's files while it builds. port_batch runs prepare too, so this step only
matters for tools run on their own (host_select, handling_dsf, the tests).

Before removing the worktree, run `.\tools\worktree-setup.ps1 -Unlink`: some
delete tools (PowerShell 5.1's Remove-Item -Recurse among them) follow
junctions and would empty the main checkout's folders.

Worktrees removed without -Unlink (the agent host deletes a finished worker's
checkout but leaves its folder and links) are cleaned up from the
main checkout with

    .\tools\worktree-setup.ps1 -Sweep [-DryRun]

In every folder under the worktree roots that `git worktree list` no longer has
(or marks prunable), it removes the junctions and directory symlinks that point
into the main checkout, the link only, never its target, and prints each one.
The roots are the parent folders of the listed worktrees (except the main
checkout's own parent, where only <main checkout name>-* folders count), the
main checkout's worktrees\ and %USERPROFILE%\.t3\worktrees\<main checkout name>.
tools\merge-pr.ps1 runs it after each merge. -DryRun only lists the links.
#>
param([switch]$Unlink, [switch]$Sweep, [switch]$DryRun)
$ErrorActionPreference = 'Stop'
$here = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
# The main checkout is the first entry of `git worktree list`.
$main = ((git -C $here worktree list --porcelain) | Where-Object { $_ -like 'worktree *' } | Select-Object -First 1).Substring(9) -replace '/', '\'

function Get-FullPath([string]$Path) { [IO.Path]::GetFullPath(($Path -replace '/', '\')).TrimEnd('\') }

function Get-LinkTarget([string]$Path) {
    # A junction's or directory symlink's target as a full path, or $null.
    $target = @((Get-Item -LiteralPath $Path -Force).Target) | Select-Object -First 1
    if (-not $target) { return $null }
    $target = $target -replace '^\\(\?\?|\\\?)\\', ''
    if (-not [IO.Path]::IsPathRooted($target)) { $target = Join-Path (Split-Path $Path) $target }
    Get-FullPath $target
}

function Find-Links([IO.DirectoryInfo]$Dir, [int]$Depth) {
    # Directory reparse points $Depth levels down from $Dir, without entering any of them
    # or a live worktree ($live, set by -Sweep) nested in it.
    try { $children = @($Dir.GetDirectories()) } catch { return }
    foreach ($child in $children) {
        if ($child.Attributes -band [IO.FileAttributes]::ReparsePoint) { $child.FullName }
        elseif ($Depth -gt 1 -and -not $live.Contains((Get-FullPath $child.FullName))) { Find-Links $child ($Depth - 1) }
    }
}

if ($Sweep) {
    $mainFull = Get-FullPath $main
    $mainParent = Split-Path $mainFull
    $mainName = Split-Path $mainFull -Leaf
    # Live worktrees: listed and not prunable (a prunable one has lost its checkout or its .git file).
    $live = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
    $current = $null
    foreach ($line in @(git -C $here worktree list --porcelain) + '') {
        if ($line -like 'worktree *') { $current = Get-FullPath $line.Substring(9) }
        elseif ($line -like 'prunable*') { $current = $null }
        elseif ($line -eq '' -and $current) { [void]$live.Add($current); $current = $null }
    }
    [void]$live.Add($mainFull)
    $roots = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
    foreach ($wt in $live) {
        $parent = Split-Path $wt
        if ($wt -ne $mainFull -and $parent -ne $mainParent) { [void]$roots.Add($parent) }
    }
    foreach ($root in (Join-Path $mainFull 'worktrees'), (Join-Path $env:USERPROFILE ".t3\worktrees\$mainName")) {
        if (Test-Path -LiteralPath $root -PathType Container) { [void]$roots.Add((Get-FullPath $root)) }
    }
    $folders = @(foreach ($root in $roots) { Get-ChildItem -LiteralPath $root -Directory -Force -ErrorAction SilentlyContinue })
    $folders += @(Get-ChildItem -LiteralPath $mainParent -Directory -Force -Filter "$mainName-*" -ErrorAction SilentlyContinue)
    # Not a live worktree, not itself a link, not a clone of its own (a .git folder, not a worktree's .git file).
    $leftover = @($folders | Sort-Object FullName -Unique | Where-Object {
        -not $live.Contains((Get-FullPath $_.FullName)) -and -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) -and
        -not (Test-Path -LiteralPath (Join-Path $_.FullName '.git') -PathType Container) })
    $verb = if ($DryRun) { 'would unlink' } else { 'unlinked' }
    $count = 0
    foreach ($dir in $leftover) {
        # The setup's links are at most two levels down (out\cache); three levels stop short of a build's car folders.
        foreach ($link in (Find-Links $dir 3)) {
            $target = Get-LinkTarget $link
            if (-not $target -or -not ($target -eq $mainFull -or $target.StartsWith("$mainFull\", [StringComparison]::OrdinalIgnoreCase))) {
                "kept $link (points to $target, outside the main checkout)"
                continue
            }
            if (-not $DryRun) { [IO.Directory]::Delete($link) }   # not recursive: removes the link only
            "$verb $link -> $target"
            $count++
        }
    }
    "sweep: $verb $count link(s) in $($leftover.Count) folder(s) that are no longer worktrees ($(@($roots) -join ', '), $mainParent\$mainName-*)"
    return
}
if ((Resolve-Path $main).Path -eq $here) { "this is the main checkout; nothing to link"; return }
$links = 'assets', 'out\vanilla', 'out\cache', 'out\tools-dl', '_ref'
# out\stock: the vanilla copy's link in worktrees made before v0.1.3 (it was called stock).
if ($Unlink) { $links += 'out\stock' }
foreach ($rel in $links) {
    $target = Join-Path $here $rel
    if ($Unlink) {
        $item = Get-Item -LiteralPath $target -Force -ErrorAction SilentlyContinue
        if ($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            [IO.Directory]::Delete($target)   # removes the link only
            "unlinked $rel"
        }
        continue
    }
    $source = Join-Path $main $rel
    if (-not (Test-Path $source)) { "skip $rel (not in the main checkout)"; continue }
    if (Test-Path $target) { "keep $rel (exists)"; continue }
    New-Item -ItemType Directory -Force -Path (Split-Path $target) | Out-Null
    New-Item -ItemType Junction -Path $target -Target $source | Out-Null
    "linked $rel -> $source"
}
if ($Unlink) { return }

# Without discs, game_data prepare cannot extract these marks/logos from the car cache.
# Seed only missing files before checking for uv. Keep each worktree's copies independent.
foreach ($name in 'fm4_emblem.xds', 'fh1_emblem.xds', 'xbox_logos.zip') {
    $rel = "out\db\$name"
    $source = Join-Path $main $rel
    $target = Join-Path $here $rel
    if ((Test-Path -LiteralPath $target) -or -not (Test-Path -LiteralPath $source -PathType Leaf)) { continue }
    New-Item -ItemType Directory -Force -Path (Split-Path $target) | Out-Null
    Copy-Item -LiteralPath $source -Destination $target
    "copied $rel from $main"
}

# Copy out\accel\dsff_accel.dll (never junction out\accel: a worktree rebuilding it must not
# write into the main checkout) only when main has a verified, matching dsff_accel.build.json.
function Get-AccelSourcesDigest([string]$AccelRoot) {
    $srcDir = Join-Path $AccelRoot 'src'
    if (-not (Test-Path -LiteralPath $srcDir -PathType Container)) { return $null }
    $latin1 = [Text.Encoding]::GetEncoding('iso-8859-1')
    $utf8 = New-Object Text.UTF8Encoding $false
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $rootPrefix = $AccelRoot.TrimEnd('\', '/') + '\'
        $srcEntries = @(Get-ChildItem -LiteralPath $srcDir -Recurse -File -Force | ForEach-Object {
            $rel = $_.FullName.Substring($rootPrefix.Length) -replace '\\', '/'
            if ($rel.Split('/') | Where-Object { $_.StartsWith('.') }) { return }
            [PSCustomObject]@{ Rel = $rel; Path = $_.FullName }
        })
        [Array]::Sort($srcEntries, [Comparison[object]]{ param($a, $b) [StringComparer]::Ordinal.Compare($a.Rel, $b.Rel) })
        $allEntries = @($srcEntries) + @([PSCustomObject]@{ Rel = 'build.ps1'; Path = (Join-Path $AccelRoot 'build.ps1') })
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
        return ([BitConverter]::ToString($sha.Hash) -replace '-', '').ToLowerInvariant()
    } finally {
        $sha.Dispose()
    }
}

function Get-ExpectedAccelAbi([string]$RepoRoot) {
    $abiPy = Join-Path $RepoRoot 'src\dsfforza\_accel\abi.py'
    if (-not (Test-Path -LiteralPath $abiPy -PathType Leaf)) { return $null }
    $m = [regex]::Match([IO.File]::ReadAllText($abiPy), '(?m)^ABI_VERSION\s*=\s*(\d+)')
    if ($m.Success) { return [int]$m.Groups[1].Value }
    return $null
}

function Get-FileSha256([string]$Path) {
    $sha = [Security.Cryptography.SHA256]::Create()
    $stream = [IO.File]::OpenRead($Path)
    try {
        return ([BitConverter]::ToString($sha.ComputeHash($stream)) -replace '-', '').ToUpperInvariant()
    } finally {
        $stream.Dispose()
        $sha.Dispose()
    }
}

$hereAccel = Join-Path $here 'out\accel\dsff_accel.dll'
$mainAccel = Join-Path $main 'out\accel\dsff_accel.dll'
if (Test-Path -LiteralPath $hereAccel) {
    "keep out\accel\dsff_accel.dll (exists)"
} elseif (Test-Path -LiteralPath $mainAccel) {
    $mainStampPath = Join-Path $main 'out\accel\dsff_accel.build.json'
    $skipReason = $null
    if (-not (Test-Path -LiteralPath $mainStampPath -PathType Leaf)) {
        $skipReason = 'missing dsff_accel.build.json in main'
    } else {
        $mainStamp = $null
        try {
            $parsed = ConvertFrom-Json (Get-Content -LiteralPath $mainStampPath -Raw)
            if ($null -ne $parsed -and ($parsed.PSObject.TypeNames -contains 'System.Management.Automation.PSCustomObject')) {
                $mainStamp = $parsed
            }
        } catch {
            $mainStamp = $null
        }
        $hereDigest = Get-AccelSourcesDigest (Join-Path $here 'tools\accel')
        $expectedAbi = Get-ExpectedAccelAbi $here
        $actualHash = Get-FileSha256 $mainAccel
        if ($null -eq $mainStamp) {
            $skipReason = 'invalid dsff_accel.build.json in main'
        } elseif (-not $hereDigest -or ($mainStamp.sources -isnot [string]) -or $mainStamp.sources -cne $hereDigest) {
            $skipReason = 'tools\accel sources differ from main stamp'
        } elseif (($mainStamp.sha256 -isnot [string]) -or -not $mainStamp.sha256 -or $mainStamp.sha256.ToUpperInvariant() -cne $actualHash) {
            $skipReason = 'main dsff_accel.dll SHA-256 does not match stamp'
        } elseif ($null -eq $expectedAbi -or $null -eq $mainStamp.abi -or ($mainStamp.abi -isnot [int] -and $mainStamp.abi -isnot [long]) -or [long]$mainStamp.abi -ne [long]$expectedAbi) {
            $skipReason = 'main dsff_accel.dll ABI does not match _accel\abi.py'
        }
    }
    if ($null -eq $skipReason) {
        New-Item -ItemType Directory -Force -Path (Split-Path $hereAccel) | Out-Null
        Copy-Item -LiteralPath $mainAccel -Destination $hereAccel -Force
        Copy-Item -LiteralPath $mainStampPath -Destination (Join-Path $here 'out\accel\dsff_accel.build.json') -Force
        "copied out\accel\dsff_accel.dll from $main"
    } else {
        "skip out\accel\dsff_accel.dll ($skipReason; run .\tools\accel\build.ps1)"
    }
} else {
    "note: out\accel\dsff_accel.dll not found in main checkout; run .\tools\accel\build.ps1 to build it (~5x faster car conversion)"
}

# Derived data (only missing files; reads the game folder, $env:DSF_GAME_DIR or
# the default, and the disc images). A failure only warns: the links are made.
$uv = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uv) { Write-Warning "uv not found (https://docs.astral.sh/uv/); run 'uv run dsff game_data prepare' later"; return }
# uv reports progress on stderr; under 'Stop', Windows PowerShell turns the
# first stderr line of a native command into a terminating error.
$ErrorActionPreference = 'Continue'
& $uv.Source run --project $here dsff game_data prepare
if ($LASTEXITCODE -ne 0) { Write-Warning "game_data prepare failed (exit $LASTEXITCODE); see above" }
