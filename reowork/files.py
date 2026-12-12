import os
import re
import tempfile
from pathlib import Path, PurePath

from reowork.config import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, Settings


def camera_capture(path: PurePath) -> tuple[str | None, str | None]:
    match = re.fullmatch(r"NVR_([^_]+)_([0-9]{14})", path.stem, flags=re.IGNORECASE)
    return (match[1], match[2]) if match else (None, None)


def workspace_path(settings: Settings, value: str | Path, *, directory: bool = False) -> Path:
    raw = Path(value)
    candidate = (settings.workspace / raw).resolve()
    if not candidate.is_relative_to(settings.workspace) or candidate.is_relative_to(
        settings.output
    ):
        raise ValueError("path must stay inside the workspace and outside the output directory")
    if directory:
        if not candidate.is_dir():
            raise FileNotFoundError("directory not found")
    else:
        if not candidate.is_file():
            raise FileNotFoundError("file not found")
        if candidate.suffix.lower() not in IMAGE_EXTENSIONS | VIDEO_EXTENSIONS:
            raise ValueError("unsupported media file")
    return candidate


def relative_path(settings: Settings, path: Path) -> str:
    return path.relative_to(settings.workspace).as_posix()


def durable_write(path: Path, content: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
        sync_directory(path.parent)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def sync_directory(path: Path):
    if os.name == "posix":
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
