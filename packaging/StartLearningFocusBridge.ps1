$ErrorActionPreference = "Stop"

$dataDirectory = Join-Path $env:LOCALAPPDATA "LearningFocus"
$extensionIdPath = Join-Path $dataDirectory "extension_id.txt"
New-Item -ItemType Directory -Path $dataDirectory -Force | Out-Null

if (Test-Path -LiteralPath $extensionIdPath) {
    $extensionId = (Get-Content -LiteralPath $extensionIdPath -Raw).Trim()
} else {
    $extensionId = (Read-Host "Paste the extension ID shown at chrome://extensions").Trim()
}

if ($extensionId -notmatch "^[a-p]{32}$") {
    Write-Error "Invalid Chrome extension ID. It must contain exactly 32 letters from a to p."
    exit 1
}

if (-not (Test-Path -LiteralPath $extensionIdPath)) {
    Set-Content -LiteralPath $extensionIdPath -Value $extensionId -Encoding Ascii
}

$bridgePath = Join-Path $PSScriptRoot "LearningFocusBridge.exe"
& $bridgePath --extension-id $extensionId
if ($LASTEXITCODE -ne 0) {
    Write-Error "The local bridge exited with code $LASTEXITCODE."
    exit $LASTEXITCODE
}
