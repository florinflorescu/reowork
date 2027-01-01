param()

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$env:Path = @(
    $env:Path
    [Environment]::GetEnvironmentVariable("Path", "Machine")
    [Environment]::GetEnvironmentVariable("Path", "User")
) -join ";"
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Warning "uv missing: winget install --id astral-sh.uv --exact . Reopen the terminal."
}
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Python environment missing. Run scripts\install-windows.ps1 (uv installs Python 3.12)."
}
Push-Location $root
try {
    # Windows PowerShell strips embedded quotes from native -c arguments.
    @'
import importlib
import sys
from pathlib import Path

print("Python:", sys.version.split()[0], sys.executable)
missing = []
for name in ("fastapi", "uvicorn", "ultralytics", "cv2", "yaml", "watchdog", "torch",
             "scipy", "lap", "googleapiclient.discovery", "google_auth_oauthlib.flow"):
    try:
        importlib.import_module(name)
    except Exception as exc:
        missing.append(name)
        print(f"Dependency {name} failed: {exc}")
if missing:
    print("Fix: rerun scripts\\install-windows.ps1; check network access and free disk space.")
    sys.exit(1)
import torch
import yaml

print("Compute:", torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CPU")
print("PyTorch:", torch.__version__, "| CUDA runtime:", torch.version.cuda)
print("GPU optional: update NVIDIA driver, then explicitly run install-windows.ps1 -Cuda.")
config = Path("config.yaml")
if config.is_file():
    try:
        settings = yaml.safe_load(config.read_text(encoding="utf-8-sig")) or {}
        if not isinstance(settings, dict):
            raise ValueError("configuration must be a YAML mapping")
    except (ValueError, yaml.YAMLError, OSError) as exc:
        print(f"Invalid config.yaml: {exc}. Fix the YAML; do not replace your existing settings.")
        sys.exit(1)
    model = Path(str(settings.get("model", "yolo26s.pt"))).expanduser()
    if model.is_file():
        print("Local model:", model)
    else:
        print(f"Model not local: {model}. First analysis needs internet; for offline use provision")
        print("trusted weights and set config.yaml model to their absolute path. No download here.")
else:
    print("config.yaml missing: run install-windows.ps1. Existing configuration is never replaced.")
'@ | & $python -
    if ($LASTEXITCODE -ne 0) {
        throw "Python prerequisite checks failed; apply the fix above."
    }
    & $python -m reowork.ffmpeg
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "FFmpeg/libx264 unavailable: winget install --id Gyan.FFmpeg --exact . Or set REOWORK_FFMPEG to ffmpeg.exe, then restart. Images still work."
    }
    if (-not (Test-Path -LiteralPath (Join-Path $root "web\dist\index.html") -PathType Leaf)) {
        Write-Warning "Frontend missing: use the Windows app artifact with prebuilt web\dist, or build from source with npm.cmd ci and npm.cmd run build in web."
    }
} finally {
    Pop-Location
}
