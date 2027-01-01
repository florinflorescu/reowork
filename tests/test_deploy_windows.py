import base64
import importlib.util
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "deploy_windows", Path(__file__).resolve().parents[1] / "scripts/deploy_windows.py"
)
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


@pytest.fixture
def release_tree(tmp_path):
    files = {
        "reowork/__main__.py": "print('app')",
        "reowork/api/app.py": "app = None",
        "reowork/ffmpeg.py": "def find_ffmpeg(): pass",
        "web/dist/index.html": "<html></html>",
        "web/dist/assets/app.js": "console.log('app');",
        "pyproject.toml": "[project]",
        "uv.lock": "version = 1",
        "config.example.yaml": "watch_enabled: false",
        "README.md": "ReoWork",
        "scripts/install-windows.ps1": "Write-Host 'install'",
        "scripts/start-windows.ps1": "Write-Host 'start'",
        "scripts/launch-windows.cmd": "@echo off",
        "scripts/diagnose-windows.ps1": "Write-Host 'diagnose'",
        "yolo26s.pt": "model",
        "config.yaml": "private config",
        "local-config/gmail.json": "secret",
        ".reowork/secrets/gmail-token.json": "token",
        "ftp_folder/private.jpg": "private image",
        "reowork/gmail-client.json": "secret",
        "reowork/__pycache__/cache.py": "cache",
        "web/node_modules/private.js": "dependency",
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return tmp_path


def test_clean_archive_includes_runtime_but_excludes_private_data(release_tree, tmp_path):
    archive = tmp_path / "release.tar.gz"
    deploy.build_archive(release_tree, archive)
    with tarfile.open(archive) as package:
        names = set(package.getnames())
    assert names == {
        "reowork/__main__.py",
        "reowork/api/app.py",
        "reowork/ffmpeg.py",
        "web/dist/index.html",
        "web/dist/assets/app.js",
        "pyproject.toml",
        "uv.lock",
        "config.example.yaml",
        "README.md",
        "scripts/install-windows.ps1",
        "scripts/start-windows.ps1",
        "scripts/launch-windows.cmd",
        "scripts/diagnose-windows.ps1",
        "yolo26s.pt",
    }


def test_archive_requires_built_ui(release_tree, tmp_path):
    (release_tree / "web/dist/index.html").unlink()
    with pytest.raises(ValueError, match="web UI is missing"):
        deploy.build_archive(release_tree, tmp_path / "release.tar.gz")


def test_archive_rejects_symlinked_assets(release_tree, tmp_path):
    try:
        (release_tree / "web/dist/secret.js").symlink_to(release_tree / "local-config/gmail.json")
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("File symlinks require Windows privileges; junctions tested separately")
        raise
    with pytest.raises(ValueError, match="symlink"):
        deploy.build_archive(release_tree, tmp_path / "release.tar.gz")


def test_remote_paths_are_literal_and_command_is_encoded():
    path = r"C:\Users\O'Brien\Reo Work"
    script = deploy.remote_extract(path, "release.tar.gz", install=True)
    assert "$destination = 'C:\\Users\\O''Brien\\Reo Work'" in script
    assert "install-windows.ps1" in script
    command = deploy.powershell_command(script)
    encoded = command.split()[-1]
    wrapped = base64.b64decode(encoded).decode("utf-16le")
    assert script in wrapped
    assert "[Console]::Error.WriteLine($_.Exception.Message)" in wrapped
    assert path not in command
    assert "ReparsePoint" in script


@pytest.mark.parametrize("fail_scp", [False, True])
@pytest.mark.parametrize("update", [False, True])
def test_deployment_transfers_archive_and_stops_on_copy_failure(
    release_tree, monkeypatch, fail_scp, update
):
    monkeypatch.setattr(deploy, "__file__", str(release_tree / "scripts/deploy_windows.py"))
    monkeypatch.setattr(deploy.shutil, "which", lambda command: f"/bin/{command}")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "deploy_windows.py",
            "user@windows",
            r"C:\Reo Work",
            "--skip-build",
            "--install",
            "--port",
            "2222",
        ]
        + (["--update"] if update else []),
    )
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[0] == "scp":
            assert command[1:3] == ["-P", "2222"]
            with tarfile.open(command[3]) as package:
                assert "web/dist/index.html" in package.getnames()
            if fail_scp:
                raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(deploy.subprocess, "run", run)
    if fail_scp:
        with pytest.raises(SystemExit) as error:
            deploy.main()
        assert error.value.code == 1
        assert len(calls) == 2
    else:
        deploy.main()
        assert len(calls) == 3
        assert calls[-1][:3] == ["ssh", "-p", "2222"]
        script = base64.b64decode(calls[-1][-1].split()[-1]).decode("utf-16le")
        assert "install-windows.ps1" in script
        assert f"$allowUpdate = {'$true' if update else '$false'}" in script
    preflight = base64.b64decode(calls[0][-1].split()[-1]).decode("utf-16le")
    assert f"$allowUpdate = {'$true' if update else '$false'}" in preflight
    assert not Path(calls[1][3]).exists()


def test_application_update_overwrites_code_but_preserves_local_files(release_tree, tmp_path):
    archive = tmp_path / "release.tar.gz"
    deploy.build_archive(release_tree, archive)
    target = tmp_path / "windows-install"
    local_files = {
        "config.yaml": "gmail:\n  enabled: true\n",
        "local-config/gmail.json": "local credentials",
        ".reowork/results.sqlite3": "local history",
        ".reowork/gmail-detections.csv": "local log",
        "ftp_folder/camera/photo.jpg": "local photo",
        ".venv/keep.txt": "local environment",
    }
    for name, content in {**local_files, "reowork/__main__.py": "old code"}.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    with tarfile.open(archive) as package:
        package.extractall(target, filter="data")
    assert (target / "reowork/__main__.py").read_text() == "print('app')"
    assert (target / "web/dist/index.html").is_file()
    for name, content in local_files.items():
        assert (target / name).read_text() == content


def test_local_package_needs_no_ssh_or_node_and_never_overwrites(
    release_tree, tmp_path, monkeypatch
):
    destination = tmp_path / "Reo Work.zip"
    monkeypatch.setattr(deploy, "__file__", str(release_tree / "scripts/deploy_windows.py"))
    monkeypatch.setattr(deploy.shutil, "which", lambda _: None)
    monkeypatch.setattr(
        sys, "argv", ["deploy_windows.py", "--package", str(destination), "--skip-build"]
    )
    deploy.main()
    original = destination.read_bytes()
    with zipfile.ZipFile(destination) as package:
        assert "scripts/launch-windows.cmd" in package.namelist()
        assert "web/dist/index.html" in package.namelist()
        assert "config.yaml" not in package.namelist()
        assert not any("node_modules" in name for name in package.namelist())
    with pytest.raises(SystemExit):
        deploy.main()
    assert destination.read_bytes() == original


def test_package_rejects_linked_parent_of_required_file(release_tree, tmp_path):
    scripts = release_tree / "scripts"
    scripts.rename(release_tree / "real-scripts")
    try:
        scripts.symlink_to(release_tree / "real-scripts", target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Directory symlinks unavailable; junctions tested in Windows smoke")
        raise
    with pytest.raises(ValueError, match="symlink"):
        deploy.build_archive(release_tree, tmp_path / "release.zip")


@pytest.mark.parametrize("name", ["private:secret.js", "CON.js", "trailing.", "bad?.js"])
def test_archive_rejects_windows_unsafe_names(tmp_path, name):
    with pytest.raises(ValueError, match="Unsupported Windows archive path"):
        deploy.archive_name(tmp_path, tmp_path / "web/dist" / name)
