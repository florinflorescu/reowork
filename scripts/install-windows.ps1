$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$env:Path = @(
    $env:Path
    [Environment]::GetEnvironmentVariable("Path", "Machine")
    [Environment]::GetEnvironmentVariable("Path", "User")
) -join ";"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw "Install uv first: winget install --id astral-sh.uv --exact . Then open a new terminal."
}

Push-Location $root
try {
    & uv sync --locked --no-dev --python 3.12
    if ($LASTEXITCODE -ne 0) {
        throw "Dependency installation failed."
    }
    & (Join-Path $root ".venv\Scripts\python.exe") -m reowork.ffmpeg
    if ($LASTEXITCODE -ne 0) {
        throw "Video encoding check failed. Fix the FFmpeg error above and rerun this installer."
    }
    if (-not (Test-Path -LiteralPath "config.yaml")) {
        $config = Get-Content -LiteralPath "config.example.yaml" -Raw -Encoding UTF8
        $config.Replace("watch_enabled: false", "watch_enabled: true") |
            Set-Content -LiteralPath "config.yaml" -Encoding UTF8
        Write-Host "Created config.yaml: FTP-folder watching enabled, Gmail disabled."
    } else {
        Write-Host "Preserving existing config.yaml and its Gmail/FTP settings."
    }
    New-Item -ItemType Directory -Path "ftp_folder" -Force | Out-Null
    Write-Host "Setup complete."
    Write-Host "Run scripts/start-windows.ps1 to start ReoWork."
} finally {
    Pop-Location
}
