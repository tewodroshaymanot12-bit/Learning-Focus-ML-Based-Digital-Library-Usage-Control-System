$ErrorActionPreference = "Stop"
$installDirectory = $PSScriptRoot
$startMenuDirectory = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Learning Focus"

Write-Host "This removes the Learning Focus application files and shortcuts."
Write-Host "Local rules and activity in $env:LOCALAPPDATA\LearningFocus will be kept."
$confirmation = Read-Host "Continue? (Y/N)"
if ($confirmation -notmatch "^[Yy]$") {
    exit 0
}

Remove-Item -LiteralPath "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\LearningFocus" -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $startMenuDirectory -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $installDirectory -Recurse -Force
