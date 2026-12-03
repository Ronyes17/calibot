# Registers two Windows scheduled tasks for Nikol's lesson ingest:
#   NikolStudyFetch - one lesson every 20 minutes, daily 19:00-02:00.
#   NikolStudyWatch - every 2 minutes, all day: asks Nikol's server whether
#                     Ron asked (in Telegram) to start ingesting now, and if
#                     so runs continuously until asked to stop or the daily cap.
# Run (PowerShell, in the calibot folder):  .\backend\tools\rg_local_setup.ps1
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without a BOM.
$ErrorActionPreference = "Stop"
$runner = Join-Path $PSScriptRoot "rg_local_runner.py"
$py = (Get-Command python).Source
# pythonw runs without opening a console window every few minutes.
$pyw = Join-Path (Split-Path $py) "pythonw.exe"
if (-not (Test-Path $pyw)) { $pyw = $py }

if (-not (Test-Path (Join-Path $PSScriptRoot "rg_local.env"))) {
  Write-Host "Missing rg_local.env - copy rg_local.env.example and fill it in." -ForegroundColor Yellow
  exit 1
}

$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew `
  -ExecutionTimeLimit (New-TimeSpan -Hours 12)

# 1) Nightly fetch: daily at 19:00, every 20 minutes for 7 hours.
$action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$runner`""
$trigger = New-ScheduledTaskTrigger -Daily -At 7:00PM
$rep = New-ScheduledTaskTrigger -Once -At 7:00PM `
  -RepetitionInterval (New-TimeSpan -Minutes 20) -RepetitionDuration (New-TimeSpan -Hours 7)
$trigger.Repetition = $rep.Repetition
Register-ScheduledTask -TaskName "NikolStudyFetch" -Action $action -Trigger $trigger `
  -Settings $settings -Description "Nikol: fetch course lessons (19:00-02:00)" -Force | Out-Null

# 2) Watcher: daily at 00:00, every 2 minutes for 24 hours.
$watch = New-ScheduledTaskAction -Execute $pyw -Argument "`"$runner`" --poll"
$wtrigger = New-ScheduledTaskTrigger -Daily -At 12:00AM
$wrep = New-ScheduledTaskTrigger -Once -At 12:00AM `
  -RepetitionInterval (New-TimeSpan -Minutes 2) -RepetitionDuration (New-TimeSpan -Hours 24)
$wtrigger.Repetition = $wrep.Repetition
Register-ScheduledTask -TaskName "NikolStudyWatch" -Action $watch -Trigger $wtrigger `
  -Settings $settings -Description "Nikol: start ingest when asked in Telegram" -Force | Out-Null
Start-ScheduledTask -TaskName "NikolStudyWatch"

Write-Host "Installed." -ForegroundColor Green
Write-Host "  NikolStudyFetch: every 20 minutes, daily 19:00-02:00."
Write-Host "  NikolStudyWatch: checks every 2 minutes whether you asked Nikol to start."
Write-Host "Test now:  python `"$runner`""
