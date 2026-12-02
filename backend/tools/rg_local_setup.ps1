# Registers a Windows scheduled task: fetch one lesson every 20 minutes,
# every day between 19:00 and 02:00.
# Run (PowerShell, in the calibot folder):  .\backend\tools\rg_local_setup.ps1
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without a BOM.
$ErrorActionPreference = "Stop"
$runner = Join-Path $PSScriptRoot "rg_local_runner.py"
$py = (Get-Command python).Source

if (-not (Test-Path (Join-Path $PSScriptRoot "rg_local.env"))) {
  Write-Host "Missing rg_local.env - copy rg_local.env.example and fill it in." -ForegroundColor Yellow
  exit 1
}

$action = New-ScheduledTaskAction -Execute $py -Argument "`"$runner`""
# Daily at 19:00, repeating every 20 minutes for 7 hours (until 02:00).
$trigger = New-ScheduledTaskTrigger -Daily -At 7:00PM
$rep = New-ScheduledTaskTrigger -Once -At 7:00PM `
  -RepetitionInterval (New-TimeSpan -Minutes 20) -RepetitionDuration (New-TimeSpan -Hours 7)
$trigger.Repetition = $rep.Repetition
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "NikolStudyFetch" -Action $action -Trigger $trigger `
  -Settings $settings -Description "Nikol: fetch course lessons (19:00-02:00)" -Force | Out-Null

Write-Host "Installed. Task 'NikolStudyFetch' runs every 20 minutes, daily 19:00-02:00." -ForegroundColor Green
Write-Host "Test now:  python `"$runner`""
