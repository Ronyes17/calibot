# Registers a Windows scheduled task that keeps Nikol's speaker agent running:
#   NikolSpeaker - starts at logon (and now), plays Nikol's announcements on the
#                  Google Nest speaker. Needs: pip install httpx pychromecast
# Run (PowerShell, in the calibot folder):  .\backend\tools\nest_agent_setup.ps1
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without a BOM.
$ErrorActionPreference = "Stop"
$agent = Join-Path $PSScriptRoot "nest_agent.py"
$py = (Get-Command python).Source
$pyw = Join-Path (Split-Path $py) "pythonw.exe"
if (-not (Test-Path $pyw)) { $pyw = $py }

if (-not (Test-Path (Join-Path $PSScriptRoot "rg_local.env"))) {
  Write-Host "Missing rg_local.env (the same file the lesson fetcher uses)." -ForegroundColor Yellow
  exit 1
}
& $py -m pip install --quiet httpx pychromecast

$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew `
  -RestartCount 99 -RestartInterval (New-TimeSpan -Minutes 1) `
  -ExecutionTimeLimit (New-TimeSpan -Days 0)
$action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$agent`""
$trigger = New-ScheduledTaskTrigger -AtLogOn
Register-ScheduledTask -TaskName "NikolSpeaker" -Action $action -Trigger $trigger `
  -Settings $settings -Description "Nikol: announcements on the Nest speaker" -Force | Out-Null
Start-ScheduledTask -TaskName "NikolSpeaker"

Write-Host "Installed and started: NikolSpeaker." -ForegroundColor Green
Write-Host "Speakers found on your network:"
& $py "$agent" --list
Write-Host "If there is more than one, add NEST_NAME=<name> to rg_local.env and run this again."
Write-Host "Then send Nikol the speaker-test command in Telegram (see the chat with Claude)."
