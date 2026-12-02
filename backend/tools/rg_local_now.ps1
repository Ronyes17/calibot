# "Study now": fetch lessons continuously while this window is open,
# regardless of the time window. Stop with Ctrl+C or by closing the window.
# Run (PowerShell, in the calibot folder):  .\backend\tools\rg_local_now.ps1
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without a BOM.
$ErrorActionPreference = "Stop"
$runner = Join-Path $PSScriptRoot "rg_local_runner.py"
Write-Host "Nikol is studying while this window stays open. Stop with Ctrl+C." -ForegroundColor Green
python "$runner" --loop
