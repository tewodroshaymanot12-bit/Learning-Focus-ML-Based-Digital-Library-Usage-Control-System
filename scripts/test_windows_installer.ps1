$ErrorActionPreference = "Stop"

$repositoryRoot = Split-Path -Parent $PSScriptRoot
$installer = Join-Path $repositoryRoot "dist\LearningFocus-Setup-x64.exe"
if (-not (Test-Path -LiteralPath $installer)) {
    throw "Run scripts\package_windows.ps1 before testing the installer."
}

$testRoot = Join-Path $env:TEMP ("LearningFocus-Installer-Test-" + [guid]::NewGuid().ToString("N"))
$installRoot = Join-Path $testRoot "install"
$localAppData = Join-Path $testRoot "appdata"
$stdoutPath = Join-Path $testRoot "bridge.stdout.txt"
$stderrPath = Join-Path $testRoot "bridge.stderr.txt"
$extensionId = "a" * 32
$bridgeProcess = $null
$httpClient = $null
$port = 0

try {
    New-Item -ItemType Directory -Path $testRoot -Force | Out-Null
    $installerProcess = Start-Process `
        -FilePath $installer `
        -ArgumentList @("--install-dir", "`"$installRoot`"") `
        -Wait `
        -PassThru `
        -NoNewWindow
    if ($installerProcess.ExitCode -ne 0) {
        throw "The installer exited with code $($installerProcess.ExitCode)."
    }

    $bridgePath = Join-Path $installRoot "LearningFocusBridge.exe"
    foreach ($requiredPath in @(
        (Join-Path $installRoot "LearningFocus.App.exe"),
        $bridgePath,
        (Join-Path $installRoot "extension\manifest.json"),
        (Join-Path $installRoot "INSTALL.txt")
    )) {
        if (-not (Test-Path -LiteralPath $requiredPath)) {
            throw "Installer output is missing: $requiredPath"
        }
    }
    Write-Output "PASS: installer extracted the dashboard, bridge, and extension."

    New-Item -ItemType Directory -Path $localAppData -Force | Out-Null
    $previousLocalAppData = $env:LOCALAPPDATA
    try {
        $env:LOCALAPPDATA = $localAppData
        $bridgeProcess = Start-Process `
            -FilePath $bridgePath `
            -ArgumentList @("--extension-id", $extensionId, "--port", "0") `
            -PassThru `
            -RedirectStandardOutput $stdoutPath `
            -RedirectStandardError $stderrPath `
            -WindowStyle Hidden
    } finally {
        $env:LOCALAPPDATA = $previousLocalAppData
    }

    $listeningLine = $null
    for ($attempt = 0; $attempt -lt 120; $attempt++) {
        if (Test-Path -LiteralPath $stdoutPath) {
            $listeningLine = Get-Content -LiteralPath $stdoutPath |
                Where-Object { $_ -match "Local classifier listening at" } |
                Select-Object -First 1
            if ($listeningLine) {
                break
            }
        }

        $bridgeProcess.Refresh()
        if ($bridgeProcess.HasExited) {
            $errorOutput = if (Test-Path -LiteralPath $stderrPath) {
                Get-Content -LiteralPath $stderrPath -Raw
            } else {
                ""
            }
            throw "The packaged bridge exited during startup. $errorOutput"
        }
        Start-Sleep -Milliseconds 500
    }
    $portMatch = [regex]::Match([string]$listeningLine, "http://127\.0\.0\.1:(\d+)")
    if (-not $portMatch.Success) {
        throw "The packaged bridge did not report a listening port."
    }
    $port = [int]$portMatch.Groups[1].Value

    $handler = [System.Net.Http.HttpClientHandler]::new()
    $handler.UseProxy = $false
    $httpClient = [System.Net.Http.HttpClient]::new($handler)
    $baseAddress = "http://127.0.0.1:$port"
    $health = $httpClient.GetStringAsync("$baseAddress/v1/health").GetAwaiter().GetResult() |
        ConvertFrom-Json
    if ($health.status -ne "ok" -or -not $health.model_loaded) {
        throw "The packaged bridge health check failed."
    }

    $tokenPath = Join-Path $localAppData "LearningFocus\bridge_token.txt"
    if (-not (Test-Path -LiteralPath $tokenPath)) {
        throw "The packaged bridge did not persist its token under LocalAppData."
    }
    $token = (Get-Content -LiteralPath $tokenPath -Raw).Trim()
    $origin = "chrome-extension://$extensionId"

    $classifyRequest = [System.Net.Http.HttpRequestMessage]::new(
        [System.Net.Http.HttpMethod]::Post,
        "$baseAddress/v1/classify"
    )
    $null = $classifyRequest.Headers.TryAddWithoutValidation("Origin", $origin)
    $null = $classifyRequest.Headers.TryAddWithoutValidation("X-Learning-Focus-Token", $token)
    $classifyRequest.Content = [System.Net.Http.StringContent]::new(
        '{"title":"Learning","description":"Study materials"}',
        [System.Text.Encoding]::UTF8,
        "application/json"
    )
    $classifyResponse = $httpClient.SendAsync($classifyRequest).GetAwaiter().GetResult()
    $classifyBody = $classifyResponse.Content.ReadAsStringAsync().GetAwaiter().GetResult()
    if (-not $classifyResponse.IsSuccessStatusCode) {
        throw "Packaged model classification failed: $classifyBody"
    }
    $classification = $classifyBody | ConvertFrom-Json
    if (-not $classification.advisory_only) {
        throw "Packaged model returned an invalid classification response."
    }

    $rulesRequest = [System.Net.Http.HttpRequestMessage]::new(
        [System.Net.Http.HttpMethod]::Post,
        "$baseAddress/v1/dashboard/rules"
    )
    $null = $rulesRequest.Headers.TryAddWithoutValidation("Origin", $origin)
    $null = $rulesRequest.Headers.TryAddWithoutValidation("X-Learning-Focus-Token", $token)
    $rulesRequest.Content = [System.Net.Http.StringContent]::new(
        '{"domains":["example.test"]}',
        [System.Text.Encoding]::UTF8,
        "application/json"
    )
    $rulesResponse = $httpClient.SendAsync($rulesRequest).GetAwaiter().GetResult()
    $rulesBody = $rulesResponse.Content.ReadAsStringAsync().GetAwaiter().GetResult()
    if (-not $rulesResponse.IsSuccessStatusCode) {
        throw "Packaged dashboard rule synchronization failed: $rulesBody"
    }
    if (-not (Test-Path -LiteralPath (Join-Path $localAppData "LearningFocus\dashboard.sqlite3"))) {
        throw "The packaged bridge did not persist its dashboard database under LocalAppData."
    }
    Write-Output "PASS: packaged bridge loaded its model, authenticated, classified, and synced rules locally."
} finally {
    if ($httpClient) {
        $httpClient.Dispose()
    }
    if ($bridgeProcess) {
        if ($port -gt 0) {
            $listener = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
                Select-Object -First 1
            if ($listener) {
                $listenerProcess = Get-CimInstance Win32_Process -Filter "ProcessId = $($listener.OwningProcess)"
                if ($listenerProcess -and $listenerProcess.ExecutablePath -eq $bridgePath) {
                    Stop-Process -Id $listener.OwningProcess -Force -ErrorAction SilentlyContinue
                }
            }
        }
        $bridgeProcess.Refresh()
        if (-not $bridgeProcess.HasExited) {
            Stop-Process -Id $bridgeProcess.Id -Force -ErrorAction SilentlyContinue
            $bridgeProcess.WaitForExit(5000)
        }
    }
    Start-Sleep -Milliseconds 500
    if (Test-Path -LiteralPath $testRoot) {
        Remove-Item -LiteralPath $testRoot -Recurse -Force
    }
}
