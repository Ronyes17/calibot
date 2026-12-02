# מתקין משימה מתוזמנת ב-Windows: קליטת שיעור מהאתר כל 20 דק' בין 19:00 ל-02:00.
# הרצה (PowerShell, בתיקיית calibot):  .\backend\tools\rg_local_setup.ps1
$ErrorActionPreference = "Stop"
$runner = Join-Path $PSScriptRoot "rg_local_runner.py"
$py = (Get-Command python).Source

if (-not (Test-Path (Join-Path $PSScriptRoot "rg_local.env"))) {
  Write-Host "חסר rg_local.env — העתק מ-rg_local.env.example ומלא." -ForegroundColor Yellow
  exit 1
}

$action  = New-ScheduledTaskAction -Execute $py -Argument "`"$runner`""
$trigger = New-ScheduledTaskTrigger -Once -At 7:00PM `
  -RepetitionInterval (New-TimeSpan -Minutes 20) -RepetitionDuration (New-TimeSpan -Hours 7)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries `
  -AllowStartIfOnBatteries
Register-ScheduledTask -TaskName "NikolStudyFetch" -Action $action -Trigger $trigger `
  -Settings $settings -Description "קליטת שיעורים מאתר הקורסים עבור ניקול" -Force

Write-Host "הותקן. המשימה 'NikolStudyFetch' תרוץ כל 20 דקות בין 19:00 ל-02:00." -ForegroundColor Green
Write-Host "בדיקה עכשיו:  python `"$runner`""
