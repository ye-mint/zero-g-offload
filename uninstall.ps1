<#
.SYNOPSIS
    One-click uninstaller for Zero-G Offload (Windows PowerShell).
.DESCRIPTION
    Safely removes Zero-G Offload from the plugin installation directory.
    By default removes the entire target directory; pass -KeepData to preserve
    your .env API keys and data/ usage/debug history while stripping plugin code.
.PARAMETER TargetDir
    Installed plugin directory to remove. Defaults to "$env:USERPROFILE/.gemini/config/plugins/zero-g-offload".
.PARAMETER KeepData
    Preserve .env and data/ inside TargetDir while deleting all other plugin files.
.PARAMETER Force
    Skip interactive confirmation prompt.
#>
[CmdletBinding()]
param(
    [string]$TargetDir = (Join-Path $env:USERPROFILE ".gemini\config\plugins\zero-g-offload"),
    [switch]$KeepData,
    [switch]$Force
)

$ErrorActionPreference = "Stop"

if (-not $TargetDir -or -not $TargetDir.Trim()) {
    throw "TargetDir cannot be empty."
}

$resolvedDst = [System.IO.Path]::GetFullPath($TargetDir).TrimEnd('\')
$driveRoot = [System.IO.Path]::GetPathRoot($resolvedDst).TrimEnd('\')
if ($resolvedDst -ieq $driveRoot -or $resolvedDst.Length -le ($driveRoot.Length + 2)) {
    throw "Refusing to uninstall from unsafe root path: $resolvedDst"
}

Write-Host "=== Zero-G Offload Uninstaller ===" -ForegroundColor Cyan

if (-not (Test-Path $resolvedDst)) {
    Write-Host "Plugin directory not found (nothing to remove): $resolvedDst" -ForegroundColor Yellow
    exit 0
}

if (-not $Force) {
    $modeNote = if ($KeepData) { " (preserving .env and data/)" } else { " (including .env and data/)" }
    $reply = Read-Host "Remove Zero-G Offload from '$resolvedDst'$modeNote? [y/N]"
    if ($reply -notin @("y", "Y", "yes", "YES")) {
        Write-Host "Uninstall cancelled."
        exit 0
    }
}

$lockedItems = @()

if ($KeepData) {
    Write-Host "[1/2] Removing plugin files while preserving .env and data/..."
    Get-ChildItem -Path $resolvedDst -Force | ForEach-Object {
        if ($_.Name -in @(".env", "data")) {
            return
        }
        try {
            Remove-Item -Path $_.FullName -Recurse -Force -ErrorAction Stop
        } catch {
            $lockedItems += $_.FullName
        }
    }
} else {
    Write-Host "[1/2] Removing plugin directory: $resolvedDst"
    Get-ChildItem -Path $resolvedDst -Recurse -Force -ErrorAction SilentlyContinue |
        Sort-Object { $_.FullName.Length } -Descending |
        ForEach-Object {
            try {
                Remove-Item -Path $_.FullName -Force -ErrorAction Stop
            } catch {
                $lockedItems += $_.FullName
            }
        }
    try {
        Remove-Item -Path $resolvedDst -Force -ErrorAction Stop
    } catch {
        if (Test-Path $resolvedDst) {
            $lockedItems += $resolvedDst
        }
    }
}

Write-Host "[2/2] Verification & Cleanup Notes"
if ($lockedItems.Count -gt 0) {
    Write-Host "Uninstall mostly completed, but some files are locked by an active Antigravity/MCP process:" -ForegroundColor Yellow
    $lockedItems | Select-Object -Unique | ForEach-Object { Write-Host "  - $_" }
    Write-Host "Restart Antigravity (or stop python MCP/ACP processes) and delete those remaining paths manually."
} elseif ($KeepData) {
    Write-Host "Uninstalled plugin code cleanly. Preserved .env and data/ at: $resolvedDst" -ForegroundColor Green
} else {
    Write-Host "Zero-G Offload completely removed from: $resolvedDst" -ForegroundColor Green
}

Write-Host "For the Codex plugin, run 'codex plugin remove zero-g-offload@zero-g-local' and 'codex plugin marketplace remove zero-g-local'."
Write-Host "For manual Codex MCP setup, run 'codex mcp remove zero_g_offload'. Remove any other client registrations separately."
