param(
    [ValidateRange(1, 65535)]
    [int]$Port = 8000,
    [string]$ListenAddress = "",
    [string[]]$AllowedHosts = @()
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$env:Path = @(
    $env:Path
    [Environment]::GetEnvironmentVariable("Path", "Machine")
    [Environment]::GetEnvironmentVariable("Path", "User")
) -join ";"
$executable = Join-Path $root ".venv\Scripts\reowork.exe"
if (-not (Test-Path -LiteralPath $executable)) {
    throw "Run scripts/install-windows.ps1 first."
}
if (-not (Test-Path -LiteralPath (Join-Path $root "config.yaml"))) {
    throw "Missing config.yaml. Run scripts/install-windows.ps1 first."
}

Push-Location $root
try {
    $python = Join-Path $root ".venv\Scripts\python.exe"
    & $python -c "import torch; print('Compute:', torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'CPU', f'(torch {torch.__version__})')"
    & $python -m reowork.ffmpeg
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Video encoding is unavailable. Images still work; fix the FFmpeg error above before analyzing videos."
    }
    if (-not (Test-Path -LiteralPath (Join-Path $root "web\dist"))) {
        Write-Warning "web\dist is missing; the API will run, but '/' returns 503 until the UI is built ('cd web; npm ci; npm run build')."
    }
    $arguments = @("--config", "config.yaml", "serve", "--port", "$Port")
    if ($ListenAddress) {
        $arguments += @("--host", $ListenAddress)
    }
    foreach ($allowedHost in $AllowedHosts) {
        $arguments += @("--allow-host", $allowedHost)
    }
    Write-Host "On this computer, open http://127.0.0.1:$Port. Press Ctrl+C to stop."
    Write-Host "For configured LAN access, use this computer's LAN IP instead of 127.0.0.1."
    & $executable @arguments
    if ($LASTEXITCODE -ne 0) {
        throw "ReoWork exited with code $LASTEXITCODE."
    }
} finally {
    Pop-Location
}
