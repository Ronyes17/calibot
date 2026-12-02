# "למד עכשיו": מריץ קליטה רציפה כל עוד החלון פתוח, בלי קשר לשעות.
# הרצה (PowerShell, בתיקיית calibot):  .\backend\tools\rg_local_now.ps1
# עצירה: Ctrl+C או סגירת החלון.
$ErrorActionPreference = "Stop"
$runner = Join-Path $PSScriptRoot "rg_local_runner.py"
Write-Host "ניקול לומדת כל עוד החלון הזה פתוח. לעצירה: Ctrl+C." -ForegroundColor Green
python "$runner" --loop
