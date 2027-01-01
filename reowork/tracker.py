import errno
import math
import subprocess
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

import cv2

from reowork.compare import center
from reowork.detector import Detector
from reowork.ffmpeg import encoder_command, encoding_error, find_ffmpeg
from reowork.models import Track
from reowork.report import draw_detections, draw_trail


class JobCancelledError(RuntimeError):
    """Raised when an in-flight analysis job is cancelled cooperatively."""


def _pipe_error(process, errors, cause: OSError):
    if cause.errno not in {errno.EPIPE, errno.EINVAL}:
        raise cause
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
    errors.seek(0)
    raise RuntimeError(encoding_error(errors.read(), process.returncode)) from cause


def track_video(
    source: Path,
    destination: Path,
    detector: Detector,
    progress: Callable[[float, str], None],
    *,
    encoder: str = "libx264",
    cancel: threading.Event | None = None,
) -> tuple[list[Track], int, float]:
    ffmpeg = find_ffmpeg()
    capture = cv2.VideoCapture(str(source))
    process = None
    temporary = destination.with_suffix(".partial.mp4")
    try:
        if not capture.isOpened():
            raise ValueError("cannot open video")
        fps = capture.get(cv2.CAP_PROP_FPS)
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError("video has an invalid frame rate")
        expected = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        ok, frame = capture.read()
        if not ok:
            raise ValueError("video has no decodable frames")
        height, width = frame.shape[:2]
        detector.start_video()
        tracks: dict[int, Track] = {}
        count = 0
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(
                encoder_command(ffmpeg, width, height, fps, temporary, encoder=encoder),
                stdin=subprocess.PIPE,
                stderr=errors,
            )
            while ok:
                if cancel is not None and cancel.is_set():
                    raise JobCancelledError("Cancelled by user")
                detections = detector.track(frame)
                canvas = draw_detections(frame, detections)
                for detection in detections:
                    identity = detection.track_id
                    if identity is None:
                        continue
                    if identity not in tracks:
                        tracks[identity] = Track(
                            track_id=identity,
                            label=detection.label,
                            first_frame=count,
                            last_frame=count,
                        )
                    track = tracks[identity]
                    x, y = center(detection.bbox)
                    track.trajectory.append((count, x, y))
                    track.last_frame = count
                    first = track.trajectory[0]
                    track.displacement = (x - first[1], y - first[2])
                    draw_trail(canvas, track.trajectory)
                try:
                    process.stdin.write(canvas.tobytes())
                except OSError as exc:
                    _pipe_error(process, errors, exc)
                count += 1
                if count == 1 or count % 5 == 0:
                    progress(
                        min(0.94, count / expected * 0.94) if expected > 0 else 0,
                        f"Tracking frame {count}" + (f" / {expected}" if expected > 0 else ""),
                    )
                ok, frame = capture.read()
            if expected > 0 and count < expected:
                raise ValueError(f"video ended early: decoded {count} of {expected} frames")
            try:
                process.stdin.close()
            except OSError as exc:
                _pipe_error(process, errors, exc)
            progress(0.96, "Finalizing H.264 video")
            if process.wait(timeout=120) != 0:
                errors.seek(0)
                raise RuntimeError(encoding_error(errors.read(), process.returncode))
        temporary.replace(destination)
        return list(tracks.values()), count, fps
    finally:
        capture.release()
        if process is not None:
            if process.poll() is None:
                process.kill()
                process.wait()
            if process.stdin is not None and not process.stdin.closed:
                try:
                    process.stdin.close()
                except OSError as exc:
                    # Preserve the encoder error if flushing a dead pipe fails again.
                    if exc.errno not in {errno.EPIPE, errno.EINVAL}:
                        raise
        temporary.unlink(missing_ok=True)
