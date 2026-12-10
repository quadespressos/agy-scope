param(
    [switch]$Uninstall,
    [switch]$PurgeData
)

$ErrorActionPreference = "Stop"

$RepoUrl = if ($env:AGY_SCOPE_REPO) { $env:AGY_SCOPE_REPO } else { "https://github.com/quadespressos/agy-scope.git" }
$TargetDir = Join-Path $env:USERPROFILE ".gemini\config\plugins\agy-scope"
$LegacyDir = Join-Path $env:USERPROFILE ".gemini\config\plugins\antigravity-context-guard"
# Installed files that launch Python; on Windows "python3" usually does not exist, so they are rewritten.
$PyConfigFiles = @("mcp_config.json", "hooks.json", "gemini-extension.json", "sidecars\monitor\sidecar.json")

function Get-AgyDataFiles {
    $dirs = @()
    if ($env:ANTIGRAVITY_HOME) { $dirs += $env:ANTIGRAVITY_HOME }
    $dirs += (Join-Path $env:USERPROFILE ".gemini\antigravity-insiders")
    $dirs += (Join-Path $env:USERPROFILE ".gemini\antigravity")
    foreach ($d in ($dirs | Select-Object -Unique)) {
        if (Test-Path $d) { Get-ChildItem -Path $d -Filter "agy_scope_*" -File -ErrorAction SilentlyContinue }
    }
}

if ($Uninstall) {
    if (Test-Path $TargetDir) {
        Write-Host "Removing AGY Scope from $TargetDir..."
        Remove-Item -Recurse -Force $TargetDir
        Write-Host "AGY Scope uninstalled."
    } else {
        Write-Host "AGY Scope is not installed at $TargetDir."
    }
    $dataFiles = @(Get-AgyDataFiles)
    if ($dataFiles.Count -gt 0) {
        if ($PurgeData) {
            Write-Host "Removing AGY Scope data files:"
            foreach ($f in $dataFiles) { Write-Host "  $($f.FullName)"; Remove-Item -Force $f.FullName }
        } else {
            Write-Host ""
            Write-Host "AGY Scope's local stats/state files were kept:"
            foreach ($f in $dataFiles) { Write-Host "  $($f.FullName)" }
            Write-Host "Re-run with '-Uninstall -PurgeData' to delete them."
        }
    }
    Write-Host "Next step: Restart Antigravity (or remove AGY Scope in Customizations -> Installed)."
    exit 0
}

function Invoke-Git {
    # Run git and stop on a non-zero exit code ($ErrorActionPreference does not cover native commands).
    $out = & git @args
    if ($LASTEXITCODE -ne 0) { throw "git $($args -join ' ') failed with exit code $LASTEXITCODE." }
    return $out
}

function Convert-PythonCommand([string]$Text, [string]$Exe) {
    # Rewrite "command": "python3" fields and "python3 ./scripts/..." command strings to $Exe.
    # Idempotent: once rewritten there is no "python3" left to match.
    $quoted = $Exe | ConvertTo-Json
    $inner = $quoted.Substring(1, $quoted.Length - 2).Replace('$', '$$')
    $shell = if ($Exe -match '\s') { '\"' + $inner + '\"' } else { $inner }
    $Text = $Text -replace '"command"(\s*):(\s*)"python3"', ('"command"$1:$2"' + $inner + '"')
    $Text = $Text -replace '"python3 ', ('"' + $shell + ' ')
    return $Text
}

function Get-NormalizedText([string]$Text) {
    return ($Text -replace "`r`n", "`n").TrimEnd()
}

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Warning "git not found on PATH. Install Git for Windows and re-run."
    exit 1
}

# Find Python 3.10+ BEFORE touching the install. The Microsoft Store "python.exe" stub in
# WindowsApps prints an install hint and exits non-zero, so the probe below rejects it.
$PyExe = $null
$PyConfigCmd = $null
$candidates = @(@{ Cmd = "python"; Args = @() }, @{ Cmd = "python3"; Args = @() }, @{ Cmd = "py"; Args = @("-3") })
foreach ($cand in $candidates) {
    if (-not (Get-Command $cand.Cmd -ErrorAction SilentlyContinue)) { continue }
    try {
        $probe = & $cand.Cmd @($cand.Args) -c "import sys; print(sys.version_info >= (3, 10)); print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $probe -and $probe[0] -eq "True" -and $probe[1]) {
            $PyExe = [string]$probe[1]
            # Bare names survive Python upgrades; the py launcher needs the resolved interpreter path.
            $PyConfigCmd = if ($cand.Args.Count -eq 0) { $cand.Cmd } else { $PyExe }
            break
        }
    } catch {}
}

if (-not $PyExe) {
    Write-Warning "Python 3.10+ not found (tried python, python3, py -3). Install Python 3.10+ from python.org and re-run."
    exit 1
}

New-Item -ItemType Directory -Force -Path (Split-Path $TargetDir) | Out-Null

if (Test-Path (Join-Path $TargetDir ".git")) {
    Write-Host "Updating existing AGY Scope install at $TargetDir..."
    foreach ($cfg in $PyConfigFiles) {
        $gitPath = $cfg -replace '\\', '/'
        $dirty = Invoke-Git -C $TargetDir status --porcelain '--' $gitPath
        if (-not $dirty) { continue }
        # Only undo the edit if it is exactly this installer's python3 rewrite; never discard user edits.
        $headText = (Invoke-Git -C $TargetDir show "HEAD:$gitPath") -join "`n"
        $current = Get-NormalizedText (Get-Content (Join-Path $TargetDir $cfg) -Raw)
        $ours = $false
        foreach ($exe in @($PyConfigCmd, "python", $PyExe)) {
            if ((Get-NormalizedText (Convert-PythonCommand $headText $exe)) -ceq $current) { $ours = $true; break }
        }
        if (-not $ours -and (Get-NormalizedText ($headText -replace '\bpython3\b', 'python')) -ceq $current) { $ours = $true }
        if (-not $ours) {
            throw "$cfg in $TargetDir has local edits beyond the installer's python3 rewrite. Commit or stash them (git -C `"$TargetDir`" stash), then re-run."
        }
        Invoke-Git -C $TargetDir checkout '--' $gitPath | Out-Null
    }
    Invoke-Git -C $TargetDir pull --ff-only
} elseif (Test-Path $TargetDir) {
    Write-Host "AGY Scope already exists at $TargetDir; running doctor..."
} else {
    Write-Host "Installing AGY Scope into $TargetDir..."
    Invoke-Git clone --depth 1 $RepoUrl $TargetDir
}

if ($PyConfigCmd -ne "python3") {
    Write-Host "Configuring AGY Scope to use '$PyConfigCmd' instead of 'python3' on Windows..."
    foreach ($cfg in $PyConfigFiles) {
        $p = Join-Path $TargetDir $cfg
        if (Test-Path $p) {
            $raw = Get-Content $p -Raw -Encoding UTF8
            $new = Convert-PythonCommand $raw $PyConfigCmd
            if ($new -cne $raw) {
                # UTF-8 without BOM so JSON parsers accept it.
                [System.IO.File]::WriteAllText($p, $new)
            }
        }
    }
}

if (Test-Path $LegacyDir) {
    Write-Host ""
    Write-Warning "Legacy plugin detected at $LegacyDir. Disable 'antigravity-context-guard' in Customizations -> Installed or remove $LegacyDir so duplicate lifecycle hooks do not fire."
    Write-Host ""
}

& $PyExe (Join-Path $TargetDir "scripts\doctor.py")
Write-Host ""
Write-Host "Next step: Restart Antigravity (or toggle AGY Scope in Customizations -> Installed)."
Write-Host "Tip: Run '$PyConfigCmd $TargetDir\scripts\transcript_metrics.py --roi' for your 7-day cache ROI report."
