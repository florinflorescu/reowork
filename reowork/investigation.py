import logging
from datetime import datetime, timedelta
from pathlib import Path, PurePath

from reowork.config import IMAGE_EXTENSIONS, Settings
from reowork.files import camera_capture, relative_path, workspace_path

logger = logging.getLogger(__name__)
LOOKBACK_SECONDS = 600


def capture_time(path: PurePath) -> datetime:
    _, timestamp = camera_capture(path)
    if timestamp is None:
        raise ValueError(f"image has no NVR capture timestamp: {path.name}")
    try:
        return datetime.strptime(timestamp, "%Y%m%d%H%M%S")
    except ValueError as exc:
        raise ValueError(f"invalid NVR capture timestamp: {path.name}") from exc


def investigation_paths(settings: Settings, source: Path) -> list[Path] | None:
    relative = Path(relative_path(settings, source))
    camera, _ = camera_capture(source)
    if camera is None or relative.parts[0].lower() == "gmail":
        return None
    captured = capture_time(source)
    cutoff = captured - timedelta(seconds=LOOKBACK_SECONDS)
    earlier = {}
    for candidate in source.parent.iterdir():
        if candidate.suffix.lower() not in IMAGE_EXTENSIONS:
            continue
        candidate_camera, _ = camera_capture(candidate)
        if candidate_camera != camera:
            continue
        try:
            timestamp = capture_time(candidate)
            if not cutoff <= timestamp < captured:
                continue
            path = workspace_path(settings, candidate)
            if path.parent != source.parent or camera_capture(path) != camera_capture(candidate):
                logger.warning(
                    "Excluding lookback alias with a different camera/view: %s", candidate.name
                )
                continue
        except (ValueError, FileNotFoundError) as exc:
            logger.warning("Excluding unavailable lookback image %s: %s", candidate.name, exc)
            continue
        earlier[path] = timestamp
    return sorted(earlier, key=lambda path: (earlier[path], path.name)) + [source]
