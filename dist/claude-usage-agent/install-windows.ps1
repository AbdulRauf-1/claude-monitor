# Claude usage agent - Windows installer.
#
# Run from this folder in PowerShell:
#     powershell -ExecutionPolicy Bypass -File .\install-windows.ps1
#
# Optional: -Label "work-laptop" to set the name shown on the dashboard
# (defaults to this computer's hostname).
#
# What it does: checks Python, backfills this machine's Claude Code history
# to the server once, then registers a scheduled task that ships new usage
# every 15 minutes. Safe to re-run.

param([string]$Label = "")

$ErrorActionPreference = "Stop"
$Here = $PSScriptRoot
$TaskName = "Claude usage shipper"

function Find-Python {
    foreach ($cmd in @("py", "python", "python3")) {
        $c = Get-Command $cmd -ErrorAction SilentlyContinue
        if (-not $c) { continue }
        # The Microsoft Store alias in WindowsApps is a stub, not a real Python.
        if ($c.Source -like "*\WindowsApps\*") { continue }
        try {
            $exe = & $c.Source -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $exe) { return $exe.Trim() }
        } catch {}
    }
    return $null
}

$python = Find-Python
if (-not $python) {
    Write-Host "Python 3.8+ was not found. Install it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), then run this again." -ForegroundColor Red
    exit 1
}
$ok = & $python -c "import sys; print(int(sys.version_info >= (3, 8)))"
if ($ok -ne "1") {
    Write-Host "Python at $python is older than 3.8. Please upgrade." -ForegroundColor Red
    exit 1
}
$pythonw = Join-Path (Split-Path $python) "pythonw.exe"
if (-not (Test-Path $pythonw)) { $pythonw = $python }
Write-Host "Python  : $python"

if ($Label) {
    $cfgPath = Join-Path $Here "config.json"
    $cfg = Get-Content $cfgPath -Raw | ConvertFrom-Json
    $cfg | Add-Member -NotePropertyName label -NotePropertyValue $Label -Force
    # UTF-8 without BOM
    [IO.File]::WriteAllText($cfgPath, ($cfg | ConvertTo-Json), (New-Object Text.UTF8Encoding $false))
    Write-Host "Label   : $Label"
}

$shipper = Join-Path $Here "agent\shipper.py"

Write-Host ""
Write-Host "Backfilling this machine's history (can take a minute)..."
& $python $shipper --once
if ($LASTEXITCODE -ne 0) {
    Write-Host "Backfill failed - check the internet connection and the token in config.json." -ForegroundColor Red
    exit 1
}

Write-Host ""
Write-Host "Setting up plan-limit capture (Claude Code status line)..."
& $python (Join-Path $Here "agent\setup_statusline.py") install
if ($LASTEXITCODE -ne 0) {
    Write-Host "Limit capture was not set up; usage is still tracked." -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Scheduling it every minute..."
$action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$shipper`" --once" -WorkingDirectory $Here
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force `
    -Description "Ships Claude Code token usage to the usage monitor every minute" | Out-Null

Write-Host ""
Write-Host "Done. This device now reports every minute." -ForegroundColor Green
Write-Host "Keep this folder where it is - the scheduled task runs from here."
Write-Host "Plan limits are recorded the next time Claude Code shows its status line (start a new session)."
Write-Host "Updates install by themselves (you'll see a notification). My page: the 'My Claude usage' shortcut on your desktop."
Write-Host "To remove: Unregister-ScheduledTask -TaskName '$TaskName' -Confirm:`$false"
Write-Host "      and: & '$python' '$Here\agent\setup_statusline.py' uninstall"
