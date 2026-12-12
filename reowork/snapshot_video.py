import subprocess
from pathlib import Path

from reowork.ffmpeg import encoder_command, encoding_error, find_ffmpeg
from reowork.models import SnapshotVideo

HOLD_SECONDS = 1
MAX_WIDTH = 960
MAX_HEIGHT = 540
CRF = 28
VIDEO_POLICY = ("snapshot-video-v1", HOLD_SECONDS, MAX_WIDTH, MAX_HEIGHT, CRF)


def build_snapshot_video(directory: Path, count: int, width: int, height: int) -> SnapshotVideo:
    if count < 2:
        raise ValueError("snapshot clips require at least two pictures")
    scale = min(1, MAX_WIDTH / width, MAX_HEIGHT / height)
    width = max(2, int(width * scale) // 2 * 2)
    height = max(2, int(height * scale) // 2 * 2)
    destination = directory / "window.mp4"
    partial = directory / "window.partial.mp4"
    timeout = max(30, count * 2)
    try:
        try:
            encoded = subprocess.run(
                encoder_command(
                    find_ffmpeg(),
                    width,
                    height,
                    1 / HOLD_SECONDS,
                    partial,
                    image_sequence=directory / "lookback-%d.jpg",
                    crf=CRF,
                ),
                capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(
                f"Snapshot video encoding timed out after {timeout} seconds"
            ) from exc
        except OSError as exc:
            raise RuntimeError(f"Unable to run FFmpeg for the snapshot video: {exc}") from exc
        if encoded.returncode:
            raise RuntimeError(encoding_error(encoded.stderr, encoded.returncode))
        if not partial.is_file() or partial.stat().st_size == 0:
            raise RuntimeError("FFmpeg did not produce the snapshot video")
        partial.replace(destination)
    finally:
        partial.unlink(missing_ok=True)
    return SnapshotVideo(
        artifact="window-video",
        hold_seconds=HOLD_SECONDS,
        duration_seconds=count * HOLD_SECONDS,
        width=width,
        height=height,
        size_bytes=destination.stat().st_size,
    )
