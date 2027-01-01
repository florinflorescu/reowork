param(
    [switch]$Cuda
)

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
    $python = Join-Path $root ".venv\Scripts\python.exe"
    if ($Cuda) {
        if (-not (Get-Command nvidia-smi -ErrorAction SilentlyContinue)) {
            throw "-Cuda was specified, but nvidia-smi was not found on PATH."
        }
        $cap = (& nvidia-smi --query-gpu=compute_cap --format=csv,noheader | Select-Object -First 1).Trim()
        # cu126 retains Pascal (sm_61, e.g. GTX 1060) support while also supporting newer NVIDIA GPUs.
        $indexUrl = "https://download.pytorch.org/whl/cu126"
        $versions = & $python -c "import importlib.metadata as m; print(m.version('torch').split('+')[0], m.version('torchvision').split('+')[0])"
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to read installed torch/torchvision versions."
        }
        $torchVer, $visionVer = $versions.Trim() -split "\s+"
        Write-Host "Detected NVIDIA GPU (compute capability $cap). Installing PyTorch $torchVer / torchvision $visionVer from $indexUrl ..."
        & uv pip install --python $python --reinstall "torch==$torchVer" "torchvision==$visionVer" --index-url $indexUrl
        if ($LASTEXITCODE -ne 0) {
            throw "CUDA PyTorch installation failed."
        }
        & $python -c "import torch; print('PyTorch:', torch.__version__, '| CUDA available:', torch.cuda.is_available(), '| Device:', torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'none')"
    }
    & $python -m reowork.ffmpeg
    if ($LASTEXITCODE -ne 0) {
        throw "Video encoding check failed. Fix the FFmpeg error above and rerun this installer."
    }
    if (-not (Test-Path -LiteralPath "config.yaml")) {
        $config = Get-Content -LiteralPath "config.example.yaml" -Raw -Encoding UTF8
        $config.Replace("watch_enabled: false", "watch_enabled: true") |
            Set-Content -LiteralPath "config.yaml" -Encoding UTF8
        Write-Host "Created config.yaml: FTP-folder watching enabled, device auto, Gmail disabled."
    } else {
        Write-Host "Preserving existing config.yaml and its Gmail/FTP settings."
    }
    New-Item -ItemType Directory -Path "ftp_folder" -Force | Out-Null
    if (-not (Test-Path -LiteralPath (Join-Path $root "web\dist"))) {
        Write-Warning "web\dist is missing. Install Node.js (20.19+ or 22.12+) and run 'cd web; npm ci; npm run build' to serve the web UI."
    }
    Write-Host "Setup complete."
    Write-Host "Run scripts/start-windows.ps1 to start ReoWork."
} finally {
    Pop-Location
}
