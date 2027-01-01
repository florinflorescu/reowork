#!/usr/bin/env python3
"""Build and transfer ReoWork to Windows over SSH/SCP, optionally updating app files."""

import argparse
import base64
import os
import re
import shutil
import subprocess
import tarfile
import uuid
import zipfile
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


def is_link(path: Path) -> bool:
    return path.is_symlink() or (getattr(path, "is_junction", lambda: False)())


def archive_name(root: Path, path: Path) -> str:
    relative = path.relative_to(root)
    for part in relative.parts:
        if (
            any(character in part for character in '<>:"\\|?*\0')
            or any(ord(character) < 32 for character in part)
            or part.endswith((" ", "."))
            or re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", part)
        ):
            raise ValueError(f"Unsupported Windows archive path: {relative}")
    return relative.as_posix()


def build_archive(root: Path, destination: Path):
    if is_link(root):
        raise ValueError(f"Refusing to package a symlink or junction: {root}")
    files = [
        root / name
        for name in (
            "pyproject.toml",
            "uv.lock",
            "config.example.yaml",
            "README.md",
            "scripts/install-windows.ps1",
            "scripts/start-windows.ps1",
            "scripts/launch-windows.cmd",
            "scripts/diagnose-windows.ps1",
        )
    ]
    for directory, pattern in (("reowork", "*.py"), ("web/dist", "*")):
        folder = root / directory
        if is_link(folder):
            raise ValueError(f"Refusing to package a symlink or junction: {folder}")
        for path in sorted(folder.rglob(pattern)):
            relative = path.relative_to(folder)
            if any(part.startswith(".") or part == "__pycache__" for part in relative.parts):
                continue
            if is_link(path) or any(is_link(parent) for parent in path.parents):
                raise ValueError(f"Refusing to package a symlink or junction: {path}")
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
        if is_link(path) or any(is_link(parent) for parent in path.parents) or not path.is_file():
            raise ValueError(f"Missing file or unsupported symlink: {path}")
        archive_name(root, path)
    if destination.suffix.lower() == ".zip":
        with zipfile.ZipFile(destination, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in files:
                archive.write(path, arcname=archive_name(root, path))
        return
    if destination.exists():
        raise ValueError(f"Refusing to overwrite an existing package: {destination}")
    with tarfile.open(destination, "w:gz") as archive:
        for path in files:
            archive.add(path, arcname=archive_name(root, path), recursive=False)


def remote_preflight(directory: str, update: bool = False) -> str:
    return f"""
$ErrorActionPreference = 'Stop'
$destination = {powershell_literal(directory)}
$allowUpdate = {"$true" if update else "$false"}
$ancestor = $destination
while ($ancestor) {{
    if (Test-Path -LiteralPath $ancestor) {{
        if ((Get-Item -LiteralPath $ancestor -Force).Attributes -band
            [IO.FileAttributes]::ReparsePoint) {{
            throw 'Destination or ancestor is a junction/symlink; choose a regular directory.'
        }}
    }}
    $ancestor = Split-Path -Parent $ancestor
}}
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
    foreach ($name in @('reowork', 'web', 'scripts', 'pyproject.toml', 'uv.lock',
        'config.example.yaml', 'README.md', 'yolo26s.pt')) {{
        $appPath = Join-Path $destination $name
        if (Test-Path -LiteralPath $appPath) {{
            $items = @((Get-Item -LiteralPath $appPath -Force))
            if (Test-Path -LiteralPath $appPath -PathType Container) {{
                $items += @(Get-ChildItem -LiteralPath $appPath -Recurse -Force)
            }}
            foreach ($item in $items) {{
                if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {{
                    throw 'Application paths contain a junction/symlink; refusing extraction.'
                }}
            }}
        }}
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
    parser.add_argument("host", nargs="?", help="Windows SSH destination, e.g. user@192.168.1.50")
    parser.add_argument("directory", nargs="?", help=r"Windows target directory, e.g. C:\ReoWork")
    parser.add_argument("--package", type=Path, help="Build a local .zip (no SSH); never overwrite")
    parser.add_argument("--port", type=int, default=22, help="SSH port (default: 22)")
    parser.add_argument("--skip-build", action="store_true", help="Use the existing web/dist build")
    parser.add_argument("--install", action="store_true", help="Also run Windows dependency setup")
    parser.add_argument(
        "--update",
        action="store_true",
        help="Overwrite packaged application files in an existing directory; preserve local data",
    )
    args = parser.parse_args()
    if args.package and (args.host or args.directory or args.install or args.update):
        parser.error("--package cannot be combined with a destination, --install or --update")
    if args.package and args.package.suffix.lower() != ".zip":
        parser.error("--package must name a .zip file")
    if not args.package and (not args.host or not args.directory):
        parser.error("host and directory are required unless --package is used")
    if not args.package and (
        args.host.startswith("-") or not re.fullmatch(r"[\w.@-]+", args.host, flags=re.ASCII)
    ):
        parser.error("host must be a hostname or IPv4 address, optionally prefixed with user@")
    if not args.package and (
        not re.match(r"^[A-Za-z]:[\\/]", args.directory)
        or any(character in args.directory for character in "\r\n\0")
    ):
        parser.error(r"directory must be an absolute Windows drive path, e.g. C:\ReoWork")
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    root = Path(__file__).resolve().parents[1]
    npm = "npm.cmd" if os.name == "nt" else "npm"
    required = ([] if args.package else ["ssh", "scp"]) + ([] if args.skip_build else [npm])
    for command in required:
        if shutil.which(command) is None:
            parser.error(f"Required local command is missing: {command}")
    try:
        if not args.skip_build:
            subprocess.run([npm, "run", "build"], cwd=root / "web", check=True)
        if args.package:
            build_archive(root, args.package)
            print(f"Package ready: {args.package}. Extract, then run scripts/launch-windows.cmd.")
            return
        ssh = ["ssh", "-p", str(args.port), "-o", "ConnectTimeout=15", args.host]
        archive = root / f".reowork-transfer-{uuid.uuid4().hex}.tar.gz"
        try:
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
        finally:
            archive.unlink(missing_ok=True)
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
