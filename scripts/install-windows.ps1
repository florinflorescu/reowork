param(
    [switch]$Cuda,
    [string]$CudaIndexUrl = ""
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
        throw "Dependency installation failed. Check network access/free disk space and rerun."
    }
    $python = Join-Path $root ".venv\Scripts\python.exe"
    if ($Cuda) {
        if (-not (Get-Command nvidia-smi -ErrorAction SilentlyContinue)) {
            throw "-Cuda needs nvidia-smi. Update the NVIDIA driver, or rerun without -Cuda for CPU."
        }
        $cap = & nvidia-smi --query-gpu=compute_cap --format=csv,noheader |
            Select-Object -First 1
        if ($LASTEXITCODE -ne 0 -or -not $cap) {
            throw "NVIDIA GPU query failed. Check the NVIDIA driver, or rerun without -Cuda."
        }
        $cap = $cap.Trim()
        $capability = [double]::Parse($cap, [Globalization.CultureInfo]::InvariantCulture)
        $versions = & $python -c "import importlib.metadata as m; print(m.version('torch').split('+')[0], m.version('torchvision').split('+')[0])"
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to read installed torch/torchvision versions."
        }
        $torchVer, $visionVer = $versions.Trim() -split "\s+"
        $indexUrl = "https://download.pytorch.org/whl/cu130"
        if ($capability -lt 6.0) {
            throw "This GPU is too old for the supported CUDA builds. Use CPU setup."
        }
        if ($capability -lt 7.5) {
            # Current CUDA 13 builds dropped Pascal/Volta; use a matching legacy wheel pair.
            $indexUrl = "https://download.pytorch.org/whl/cu126"
            $torchVer = "2.7.1"
            $visionVer = "0.22.1"
        }
        if ($CudaIndexUrl) {
            $indexUrl = $CudaIndexUrl
        }
        Write-Host "Detected NVIDIA GPU ($cap). Installing torch $torchVer / torchvision $visionVer from $indexUrl ..."
        & uv pip install --python $python --reinstall "torch==$torchVer" "torchvision==$visionVer" --index-url $indexUrl
        if ($LASTEXITCODE -ne 0) {
            throw "CUDA wheel installation failed. Check driver/wheel compatibility; choose -CudaIndexUrl or use CPU setup."
        }
        & $python -c "import torch; print('PyTorch:', torch.__version__, '| CUDA available:', torch.cuda.is_available()); assert torch.cuda.is_available(), 'CUDA unavailable: update the NVIDIA driver or use CPU setup'"
        if ($LASTEXITCODE -ne 0) {
            throw "CUDA validation failed. Check the NVIDIA driver; CPU remains supported."
        }
    }
    & $python -m reowork.ffmpeg
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Video encoding unavailable. Install FFmpeg: winget install --id Gyan.FFmpeg --exact . Images still work; restart after fixing FFmpeg."
    }
    if (-not (Test-Path -LiteralPath "config.yaml")) {
        [IO.File]::Copy(
            (Join-Path $root "config.example.yaml"), (Join-Path $root "config.yaml"), $false
        )
        Write-Host "Created config.yaml from safe defaults. Select your source folder in Settings; watching and original deletion are not automatically enabled."
    } else {
        Write-Host "Preserving existing config.yaml and its Gmail/FTP settings."
    }
    New-Item -ItemType Directory -Path "ftp_folder" -Force | Out-Null
    if (-not (Test-Path -LiteralPath (Join-Path $root "web\dist\index.html"))) {
        Write-Warning "web\dist is missing. Prefer the prebuilt Windows artifact (no Node needed). Source setup: install Node.js 22.12+ and run 'cd web; npm.cmd ci; npm.cmd run build'."
    }
    Write-Host "Setup complete."
    Write-Host "Double-click scripts\launch-windows.cmd to start ReoWork."
} finally {
    Pop-Location
}
