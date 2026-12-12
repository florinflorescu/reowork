#!/usr/bin/env python3
"""Build and transfer ReoWork to Windows over SSH/SCP, optionally updating app files."""

import argparse
import base64
import re
import shutil
import subprocess
import tarfile
import tempfile
import uuid
from pathlib import Path


def powershell_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def powershell_command(script: str) -> str:
    wrapped = (
        "$ProgressPreference = 'SilentlyContinue'\ntry {\n" + script + "\n} catch {\n"
        "    [Console]::Error.WriteLine($_.Exception.Message)\n"
        "    exit 1\n"
        "}\n"
    )
    encoded = base64.b64encode(wrapped.encode("utf-16le")).decode("ascii")
    return f"powershell.exe -NoProfile -NonInteractive -EncodedCommand {encoded}"


def build_archive(root: Path, destination: Path):
    files = [
        root / name
        for name in (
            "pyproject.toml",
            "uv.lock",
            "config.example.yaml",
            "README.md",
            "scripts/install-windows.ps1",
            "scripts/start-windows.ps1",
        )
    ]
    for directory, pattern in (("reowork", "*.py"), ("web/dist", "*")):
        folder = root / directory
        if folder.is_symlink():
            raise ValueError(f"Refusing to package a symlink: {folder}")
        for path in sorted(folder.rglob(pattern)):
            relative = path.relative_to(folder)
            if any(part.startswith(".") or part == "__pycache__" for part in relative.parts):
                continue
            if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
                raise ValueError(f"Refusing to package a symlink: {path}")
            if path.is_file():
                files.append(path)
    if not (root / "reowork/__main__.py").is_file():
        raise ValueError("The application source is missing")
    if not (root / "web/dist/index.html").is_file():
        raise ValueError("The web UI is missing; run cd web && npm ci && npm run build")
    model = root / "yolo26s.pt"
    if model.is_file():
        files.append(model)
    for path in files:
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Missing file or unsupported symlink: {path}")
    with tarfile.open(destination, "w:gz") as archive:
        for path in files:
            archive.add(path, arcname=path.relative_to(root).as_posix(), recursive=False)


def remote_preflight(directory: str, update: bool = False) -> str:
    return f"""
$ErrorActionPreference = 'Stop'
$destination = {powershell_literal(directory)}
$allowUpdate = {"$true" if update else "$false"}
if (-not (Get-Command tar.exe -ErrorAction SilentlyContinue)) {{
    throw 'Windows tar.exe is required.'
}}
if (Test-Path -LiteralPath $destination) {{
    if (-not (Test-Path -LiteralPath $destination -PathType Container)) {{
        throw 'Destination must be a directory.'
    }}
    if (-not $allowUpdate -and (
        Get-ChildItem -LiteralPath $destination -Force | Select-Object -First 1
    )) {{
        throw 'Destination is not empty. Use --update to replace app files and keep local data.'
    }}
}}
"""


def remote_extract(directory: str, archive_name: str, install: bool, update: bool = False) -> str:
    script = (
        remote_preflight(directory, update)
        + f"""
$archive = Join-Path $HOME {powershell_literal(archive_name)}
if (-not (Test-Path -LiteralPath $destination)) {{
    New-Item -ItemType Directory -Path $destination -Force | Out-Null
}}
& tar.exe -xzf $archive -C $destination
if ($LASTEXITCODE -ne 0) {{ throw 'Archive extraction failed; the archive was retained.' }}
Remove-Item -LiteralPath $archive
Write-Host "Application copied to $destination"
"""
    )
    if install:
        script += """
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (
    Join-Path $destination 'scripts/install-windows.ps1'
)
if ($LASTEXITCODE -ne 0) { throw 'Windows setup failed; transferred files were retained.' }
"""
    return script


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", help="Windows SSH destination, e.g. user@192.168.1.50")
    parser.add_argument("directory", help=r"Windows target directory, e.g. C:\ReoWork")
    parser.add_argument("--port", type=int, default=22, help="SSH port (default: 22)")
    parser.add_argument("--skip-build", action="store_true", help="Use the existing web/dist build")
    parser.add_argument("--install", action="store_true", help="Also run Windows dependency setup")
    parser.add_argument(
        "--update",
        action="store_true",
        help="Overwrite packaged application files in an existing directory; preserve local data",
    )
    args = parser.parse_args()
    if args.host.startswith("-") or not re.fullmatch(r"[\w.@-]+", args.host, flags=re.ASCII):
        parser.error("host must be a hostname or IPv4 address, optionally prefixed with user@")
    if not re.match(r"^[A-Za-z]:[\\/]", args.directory) or any(
        character in args.directory for character in "\r\n\0"
    ):
        parser.error(r"directory must be an absolute Windows drive path, e.g. C:\ReoWork")
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    root = Path(__file__).resolve().parents[1]
    required = ["ssh", "scp"] + ([] if args.skip_build else ["npm"])
    for command in required:
        if shutil.which(command) is None:
            parser.error(f"Required local command is missing: {command}")
    try:
        if not args.skip_build:
            subprocess.run(["npm", "run", "build"], cwd=root / "web", check=True)
        ssh = ["ssh", "-p", str(args.port), "-o", "ConnectTimeout=15", args.host]
        with tempfile.TemporaryDirectory(prefix="reowork-transfer-") as temporary:
            archive = Path(temporary) / f"reowork-{uuid.uuid4().hex}.tar.gz"
            build_archive(root, archive)
            print(f"Application package: {archive.stat().st_size / 1024 / 1024:.1f} MB", flush=True)
            subprocess.run(
                [*ssh, powershell_command(remote_preflight(args.directory, args.update))],
                check=True,
            )
            subprocess.run(
                ["scp", "-P", str(args.port), str(archive), f"{args.host}:{archive.name}"],
                check=True,
            )
            subprocess.run(
                [
                    *ssh,
                    powershell_command(
                        remote_extract(args.directory, archive.name, args.install, args.update)
                    ),
                ],
                check=True,
            )
    except subprocess.CalledProcessError as exc:
        parser.exit(
            1,
            f"Deployment failed: {exc.cmd[0]} exited with status {exc.returncode}. "
            "See the error above.\n",
        )
    except (OSError, ValueError, tarfile.TarError) as exc:
        parser.exit(1, f"Deployment failed: {exc}\n")
    print("Transfer complete. On Windows, run:")
    if not args.install:
        print(
            "powershell.exe -NoProfile -ExecutionPolicy Bypass -File "
            f'"{args.directory}\\scripts\\install-windows.ps1"'
        )
    print(
        "powershell.exe -NoProfile -ExecutionPolicy Bypass -File "
        f'"{args.directory}\\scripts\\start-windows.ps1"'
    )


if __name__ == "__main__":
    main()
