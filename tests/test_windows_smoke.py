"""Windows runtime checks without model downloads or privileged symlink creation."""

import base64
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows runtime smoke")
ROOT = Path(__file__).resolve().parents[1]


def powershell(script, **kwargs):
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    return subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-EncodedCommand",
            encoded,
        ],
        check=True,
        capture_output=True,
        text=True,
        **kwargs,
    )


def test_windows_script_syntax_and_parameter_validation():
    powershell(
        r"""
$ErrorActionPreference = 'Stop'
foreach ($file in Get-ChildItem -LiteralPath scripts -Filter *.ps1) {
    $tokens = $null
    $errors = $null
    [void][Management.Automation.Language.Parser]::ParseFile($file.FullName,
        [ref]$tokens, [ref]$errors)
    if ($errors.Count) { throw ($errors | Out-String) }
}
""",
        cwd=ROOT,
    )
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "scripts/start-windows.ps1"),
            "-Port",
            "0",
        ],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert result.returncode != 0
    assert "ValidateRange" in result.stderr or "range" in result.stderr.lower()


def test_real_diagnostics_preserve_python_quotes_in_windows_powershell(tmp_path):
    root = tmp_path / "Reo Work & safe"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    shutil.copyfile(ROOT / "scripts/diagnose-windows.ps1", scripts / "diagnose-windows.ps1")
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(root / ".venv")],
        check=True,
        capture_output=True,
    )
    model = root / "offline weights.pt"
    model.write_bytes(b"Diagnostic must not load or replace weights")
    config = root / "config.yaml"
    config.write_text(f"model: '{model.as_posix()}'\nwatch_enabled: false\n")
    expected = config.read_bytes()
    result = powershell(
        "$ErrorActionPreference = 'Stop'\n& '.\\scripts\\diagnose-windows.ps1'\n",
        cwd=root,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(path for path in sys.path if path)},
        timeout=60,
    )
    assert "Python:" in result.stdout
    assert "Compute:" in result.stdout
    assert f"Local model: {model}" in result.stdout
    assert "Frontend missing" in result.stdout + result.stderr
    assert config.read_bytes() == expected
    assert model.read_bytes() == b"Diagnostic must not load or replace weights"


def test_cmd_launcher_paths_with_spaces_and_existing_install(tmp_path):
    root = tmp_path / "Reo Work & safe"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    shutil.copyfile(ROOT / "scripts/launch-windows.cmd", scripts / "launch-windows.cmd")
    python = root / ".venv/Scripts/python.exe"
    python.parent.mkdir(parents=True)
    python.touch()
    (root / "config.yaml").write_text("preserve me")
    (scripts / "install-windows.ps1").write_text("throw 'Installer must not run'")
    (scripts / "start-windows.ps1").write_text(
        "param([int]$Port)\n"
        'if ($Port -ne 8123) { throw "Arguments lost" }\n'
        'Set-Content -LiteralPath (Join-Path $PSScriptRoot "started.txt") -Value "ready"\n'
    )
    # /s strips the outer pair; retain quotes around the batch path itself.
    result = subprocess.run(
        f'cmd.exe /d /s /c ""{scripts / "launch-windows.cmd"}" -Port 8123"',
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert (scripts / "started.txt").read_text().strip() == "ready"
    assert (root / "config.yaml").read_text() == "preserve me"


@pytest.mark.parametrize("existing", [False, True])
def test_installer_preserves_configuration_and_does_not_enable_watching(tmp_path, existing):
    root = tmp_path / "Reo Work"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    shutil.copyfile(ROOT / "scripts/install-windows.ps1", scripts / "install-windows.ps1")
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(root / ".venv")],
        check=True,
        capture_output=True,
    )
    # Stub only the encoder diagnostic; run the actual installer and Python process.
    runtime = root / "reowork"
    runtime.mkdir()
    (runtime / "__init__.py").touch()
    (runtime / "ffmpeg.py").write_text("print('Synthetic FFmpeg diagnostic passed')")
    defaults = "watch_enabled: false\nretention_enabled: false\nsource_retention_enabled: false\n"
    (root / "config.example.yaml").write_text(defaults)
    if existing:
        (root / "config.yaml").write_text("workspace: 'D:/Private Source'\nwatch_enabled: true\n")
    expected = (
        (root / "config.yaml").read_bytes()
        if existing
        else (root / "config.example.yaml").read_bytes()
    )
    powershell(
        "$ErrorActionPreference = 'Stop'\n"
        "function uv { $global:LASTEXITCODE = 0 }\n"
        "& '.\\scripts\\install-windows.ps1'\n",
        cwd=root,
    )
    assert (root / "config.yaml").read_bytes() == expected


def test_deployment_rejects_junction_without_admin(tmp_path):
    spec = importlib.util.spec_from_file_location("deploy", ROOT / "scripts/deploy_windows.py")
    deploy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(deploy)
    target = tmp_path / "Real Data"
    target.mkdir()
    junction = tmp_path / "Reo Work"
    subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(target)],
        check=True,
        capture_output=True,
        text=True,
    )
    try:
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-EncodedCommand",
                deploy.powershell_command(deploy.remote_preflight(str(junction), True)).split()[-1],
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0
        assert "junction/symlink" in result.stderr
        with pytest.raises(ValueError, match="junction"):
            deploy.build_archive(junction, tmp_path / "app.zip")
    finally:
        os.rmdir(junction)
    assert target.is_dir()


def test_real_http_readiness_with_dummy_detector_and_source_safe_defaults(tmp_path):
    source = tmp_path / "Source originals"
    source.mkdir()
    original = source / "keep.txt"
    original.write_text("never delete")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    program = """
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock
from zoneinfo import ZoneInfo, reset_tzpath
import uvicorn
from reowork.api.app import create_app
from reowork.config import Settings
from reowork.pipeline import AnalysisService
reset_tzpath(())
ZoneInfo.clear_cache()
assert datetime(2026, 1, 1, tzinfo=ZoneInfo("Europe/Bucharest")).utcoffset() == timedelta(hours=2)
assert datetime(2026, 7, 1, tzinfo=ZoneInfo("Europe/Bucharest")).utcoffset() == timedelta(hours=3)
assert datetime(2026, 1, 1, tzinfo=ZoneInfo("UTC")).utcoffset() == timedelta(0)
settings = Settings(workspace=Path(sys.argv[1]), output=Path(sys.argv[2]))
assert not settings.watch_enabled
assert not settings.retention_enabled
assert not settings.source_retention_enabled
service = AnalysisService(settings, detector=Mock())
uvicorn.run(create_app(settings, service, web_dist=Path(sys.argv[3])),
            host="127.0.0.1", port=int(sys.argv[4]), log_level="error")
"""
    web = tmp_path / "Web UI"
    web.mkdir()
    (web / "index.html").write_text("<html>Smoke ready</html>")
    process = subprocess.Popen(
        [sys.executable, "-c", program, str(source), str(tmp_path / "Output"), str(web), str(port)],
        cwd=ROOT,
    )
    try:
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            assert process.poll() is None, "Dummy-detector server exited before readiness"
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1) as response:
                    assert response.status == 200
                    assert b"Smoke ready" in response.read()
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/source-folders", timeout=5
                ) as response:
                    roots = [root["path"] for root in json.load(response)["roots"]]
                    assert len(roots) == len(set(roots))
                break
            except OSError:
                time.sleep(0.2)
        else:
            pytest.fail("Server did not become ready within 45 seconds")
    finally:
        process.terminate()
        process.wait(timeout=15)
    assert original.read_text() == "never delete"
