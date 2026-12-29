<#
.SYNOPSIS
    One-click installer for Zero-G Offload (Windows PowerShell).
.DESCRIPTION
    Checks Python 3.10+, installs required MCP dependencies, copies plugin files
    to the target Antigravity/plugin directory while preserving existing .env and
    data/, optionally writes DEEPSEEK_API_KEY safely to .env, and runs doctor checks.
.PARAMETER TargetDir
    Destination plugin directory. Defaults to "$env:USERPROFILE\.gemini\config\plugins\zero-g-offload".
.PARAMETER ApiKey
    Optional DeepSeek API key written directly to .env (never printed to stdout).
.PARAMETER SkipUiBuild
    Skip rebuilding ui/dist/dashboard.html even if npm/node are available.
#>
[CmdletBinding()]
param(
    [string]$TargetDir = (Join-Path $env:USERPROFILE ".gemini\config\plugins\zero-g-offload"),
    [string]$ApiKey = "",
    [switch]$SkipUiBuild
)

$ErrorActionPreference = "Stop"
$SourceDir = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host "=== Zero-G Offload Installer ===" -ForegroundColor Cyan

# 1. Check Python >= 3.10
$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pythonCmd) {
    throw "Python 3.10+ was not found in PATH. Please install Python 3.10+ first."
}
$pyVer = & python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
Write-Host "[1/5] Python detected: $pyVer ($($pythonCmd.Source))"

$pyOk = & python -c "import sys; print(1 if sys.version_info >= (3, 10) else 0)"
if ($pyOk.Trim() -ne "1") {
    throw "Python 3.10 or newer is required (found $pyVer)."
}

# 2. Ensure mcp package is installed
Write-Host "[2/5] Checking Python 'mcp' dependency..."
$hasMcp = & python -c "import importlib.util; print(1 if importlib.util.find_spec('mcp') else 0)"
if ($hasMcp.Trim() -ne "1") {
    Write-Host "      Installing 'mcp' via pip..."
    & python -m pip install --quiet --upgrade mcp
    if ($LASTEXITCODE -ne 0) { throw "Failed to install Python package 'mcp'." }
} else {
    Write-Host "      'mcp' package already installed."
}

# 3. Copy files cleanly into TargetDir (preserving .env and data/)
$resolvedSrc = (Resolve-Path $SourceDir).Path.TrimEnd('\')
$resolvedDst = [System.IO.Path]::GetFullPath($TargetDir).TrimEnd('\')
if ($resolvedSrc -ieq $resolvedDst) {
    Write-Host "[3/5] Installing in-place at $resolvedDst"
} else {
    Write-Host "[3/5] Installing files to $resolvedDst..."
    if (-not (Test-Path $resolvedDst)) {
        New-Item -ItemType Directory -Path $resolvedDst -Force | Out-Null
    }
    robocopy $resolvedSrc $resolvedDst /E /XD ".git" "__pycache__" ".pytest_cache" "data" "ui\node_modules" /XF ".env" "*.log" | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy failed with exit code $LASTEXITCODE" }
}

# 4. Initialize .env safely without overwriting existing keys
$envPath = Join-Path $resolvedDst ".env"
$envExamplePath = Join-Path $resolvedDst ".env.example"
if (-not (Test-Path $envPath)) {
    if (Test-Path $envExamplePath) {
        Copy-Item -Path $envExamplePath -Destination $envPath
    } else {
        "DEEPSEEK_API_KEY=" | Set-Content -Path $envPath -Encoding UTF8
    }
}

if ($ApiKey -and $ApiKey.Trim()) {
    $cleanKey = $ApiKey.Trim()
    $lines = Get-Content -Path $envPath -Encoding UTF8
    $updated = $false
    $outLines = foreach ($line in $lines) {
        if ($line -match '^\s*DEEPSEEK_API_KEY\s*=') {
            $updated = $true
            "DEEPSEEK_API_KEY=$cleanKey"
        } else {
            $line
        }
    }
    if (-not $updated) {
        $outLines += "DEEPSEEK_API_KEY=$cleanKey"
    }
    $outLines | Set-Content -Path $envPath -Encoding UTF8
    Write-Host "[4/5] Saved API key to .env (masked)."
} else {
    Write-Host "[4/5] .env ready at $envPath"
}

# Ensure prebuilt UI exists; rebuild only if missing or requested
$distHtml = Join-Path $resolvedDst "ui\dist\dashboard.html"
if ((-not $SkipUiBuild) -and (-not (Test-Path $distHtml))) {
    $npmCmd = Get-Command npm -ErrorAction SilentlyContinue
    if ($npmCmd) {
        Push-Location (Join-Path $resolvedDst "ui")
        try {
            & npm install --no-audit --no-fund
            & node build.mjs
        } finally {
            Pop-Location
        }
    }
}

# 5. Run environment doctor + print integration guide
Write-Host "[5/5] Running Zero-G Offload environment check..."
$delegateScript = Join-Path $resolvedDst "scripts\zero_g_offload.py"
& python $delegateScript doctor
Write-Host ""
Write-Host "Installation complete!" -ForegroundColor Green
Write-Host " - Plugin path : $resolvedDst"
Write-Host " - Config file : $(Join-Path $resolvedDst 'config\settings.jsonc')"
Write-Host " - To connect Codex, run the following command"
Write-Host ('   python "{0}"' -f (Join-Path $resolvedDst 'scripts\install_codex.py'))
Write-Host " - To export MCP/ACP snippets for other clients, run"
Write-Host ('   python "{0}" export-mcp-config --host all' -f $delegateScript)
