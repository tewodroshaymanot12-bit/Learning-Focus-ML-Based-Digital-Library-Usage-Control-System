$ErrorActionPreference = "Stop"

$repositoryRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repositoryRoot ".venv\Scripts\python.exe"
$model = Join-Path $repositoryRoot "models\website_classifier.joblib"
$workRoot = Join-Path $repositoryRoot "packaging\work"
$payloadRoot = Join-Path $workRoot "payload"
$bridgeOutput = Join-Path $workRoot "bridge"
$desktopOutput = Join-Path $workRoot "desktop"
$setupOutput = Join-Path $workRoot "setup"
$artifactRoot = Join-Path $repositoryRoot "dist"
$payloadZip = Join-Path $workRoot "payload.zip"

if (-not (Test-Path -LiteralPath $python)) {
    throw "Project virtual environment not found: $python"
}
if (-not (Test-Path -LiteralPath $model)) {
    throw "Trained classifier not found: $model. Train the model before packaging."
}

if (Test-Path -LiteralPath $workRoot) {
    Remove-Item -LiteralPath $workRoot -Recurse -Force
}
New-Item -ItemType Directory -Path $payloadRoot, $bridgeOutput, $desktopOutput, $setupOutput, $artifactRoot -Force | Out-Null

& $python -m pip install -r (Join-Path $repositoryRoot "packaging\requirements.txt")
if ($LASTEXITCODE -ne 0) {
    throw "Could not install packaging dependencies."
}

$bridgeArguments = @(
    "-m", "PyInstaller",
    "--clean",
    "--noconfirm",
    "--onefile",
    "--name", "LearningFocusBridge",
    "--distpath", $bridgeOutput,
    "--workpath", (Join-Path $workRoot "pyinstaller"),
    "--specpath", (Join-Path $workRoot "spec"),
    "--paths", $repositoryRoot,
    "--add-data", "$model;models",
    "--hidden-import", "scripts.dashboard_store",
    "--hidden-import", "scripts.text_processing",
    "--hidden-import", "sklearn.feature_extraction.text",
    "--hidden-import", "sklearn.linear_model._logistic",
    "--hidden-import", "sklearn.multiclass",
    "--exclude-module", "pandas",
    "--exclude-module", "pyarrow",
    "--exclude-module", "matplotlib",
    "--exclude-module", "pytest",
    "--exclude-module", "torch",
    "--exclude-module", "cupy",
    "--exclude-module", "dask",
    (Join-Path $repositoryRoot "scripts\local_bridge.py")
)
& $python @bridgeArguments
if ($LASTEXITCODE -ne 0) {
    throw "Could not build the self-contained Python bridge."
}

$desktopProject = Join-Path $repositoryRoot "desktop\LearningFocus.App\LearningFocus.App.csproj"
& dotnet publish $desktopProject `
    --configuration Release `
    --runtime win-x64 `
    --self-contained true `
    --output $desktopOutput `
    -p:PublishSingleFile=true `
    -p:IncludeNativeLibrariesForSelfExtract=true
if ($LASTEXITCODE -ne 0) {
    throw "Could not publish the self-contained dashboard."
}

Copy-Item -Path (Join-Path $desktopOutput "*") -Destination $payloadRoot -Recurse -Force
Copy-Item -LiteralPath (Join-Path $bridgeOutput "LearningFocusBridge.exe") -Destination $payloadRoot -Force
Copy-Item -LiteralPath (Join-Path $repositoryRoot "packaging\StartLearningFocusBridge.ps1") -Destination $payloadRoot -Force
Copy-Item -LiteralPath (Join-Path $repositoryRoot "packaging\UninstallLearningFocus.ps1") -Destination $payloadRoot -Force
Copy-Item -LiteralPath (Join-Path $repositoryRoot "packaging\INSTALL.txt") -Destination $payloadRoot -Force
Copy-Item -LiteralPath (Join-Path $repositoryRoot "extension") -Destination $payloadRoot -Recurse -Force

Compress-Archive -Path (Join-Path $payloadRoot "*") -DestinationPath $payloadZip -CompressionLevel Optimal
if ($LASTEXITCODE -ne 0) {
    throw "Could not assemble the offline payload."
}

$setupProject = Join-Path $repositoryRoot "packaging\Setup\LearningFocus.Setup.csproj"
& dotnet publish $setupProject `
    --configuration Release `
    --runtime win-x64 `
    --self-contained true `
    --output $setupOutput `
    -p:PublishSingleFile=true `
    -p:PayloadZipPath="$payloadZip"
if ($LASTEXITCODE -ne 0) {
    throw "Could not build the per-user installer."
}

$installer = Join-Path $artifactRoot "LearningFocus-Setup-x64.exe"
Copy-Item -LiteralPath (Join-Path $setupOutput "LearningFocus.Setup.exe") -Destination $installer -Force
Write-Host "Offline installer created: $installer"

& powershell.exe -NoProfile -ExecutionPolicy Bypass -File `
    (Join-Path $repositoryRoot "scripts\test_windows_installer.ps1")
if ($LASTEXITCODE -ne 0) {
    throw "The generated installer failed its isolated installation test."
}
