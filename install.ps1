$ErrorActionPreference = "Stop"

$RepoUrl = if ($env:AGY_SCOPE_REPO) { $env:AGY_SCOPE_REPO } else { "https://github.com/quadespressos/agy-scope.git" }
$TargetDir = Join-Path $env:USERPROFILE ".gemini\config\plugins\agy-scope"

New-Item -ItemType Directory -Force -Path (Split-Path $TargetDir) | Out-Null

if (Test-Path (Join-Path $TargetDir ".git")) {
    Write-Host "Updating existing AGY Scope install at $TargetDir..."
    git -C $TargetDir pull --ff-only
} elseif (Test-Path $TargetDir) {
    Write-Host "AGY Scope already exists at $TargetDir; running doctor..."
} else {
    Write-Host "Installing AGY Scope into $TargetDir..."
    git clone --depth 1 $RepoUrl $TargetDir
}

$PyCmd = $null
foreach ($cand in @("python3", "python")) {
    if (Get-Command $cand -ErrorAction SilentlyContinue) {
        try {
            $ver = & $cand -c "import sys; print(sys.version_info >= (3, 10))" 2>$null
            if ($ver -eq "True") { $PyCmd = $cand; break }
        } catch {}
    }
}

if (-not $PyCmd) {
    Write-Warning "Python 3.10+ not found on PATH. Install Python 3.10+ and re-run."
    exit 1
}

if ($PyCmd -ne "python3") {
    Write-Host "Configuring AGY Scope to use '$PyCmd' instead of 'python3' on Windows..."
    foreach ($cfg in @("mcp_config.json", "hooks.json")) {
        $p = Join-Path $TargetDir $cfg
        if (Test-Path $p) {
            (Get-Content $p -Raw) -replace '\bpython3\b', $PyCmd | Set-Content $p -NoNewline
        }
    }
}

& $PyCmd (Join-Path $TargetDir "scripts\doctor.py")
Write-Host ""
Write-Host "Next step: Restart Antigravity (or toggle AGY Scope in Customizations -> Installed)."
Write-Host "Tip: Run '$PyCmd $TargetDir\scripts\transcript_metrics.py --roi' for your 7-day cache ROI report."
