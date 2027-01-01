import os
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest

from reowork.config import Settings
from reowork.models import Detection
from reowork.pipeline import AnalysisService


@pytest.fixture(autouse=True)
def windows_symlink_support(monkeypatch):
    if os.name != "nt":
        return
    original = Path.symlink_to

    def symlink(path, target, target_is_directory=False):
        try:
            return original(path, target, target_is_directory=target_is_directory)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                if target_is_directory:
                    subprocess.run(
                        ["cmd", "/c", "mklink", "/J", str(path), str(target)],
                        check=True,
                        capture_output=True,
                    )
                    return
                pytest.skip("Windows file symlinks require Developer Mode or elevated privileges")
            raise

    monkeypatch.setattr(Path, "symlink_to", symlink)


class ShapeDetector:
    def __init__(self):
        self.calls = 0
        self.starts = 0

    def detect(self, frame):
        self.calls += 1
        mask = cv2.inRange(frame, (150, 150, 150), (255, 255, 255))
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        detections = []
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)
            detections.append(Detection(label="person", confidence=0.9, bbox=(x, y, x + w, y + h)))
        return detections

    def start_video(self):
        self.starts += 1

    def track(self, frame):
        return [d.model_copy(update={"track_id": 1}) for d in self.detect(frame)]


@pytest.fixture
def settings(tmp_path):
    workspace = tmp_path / "media"
    workspace.mkdir()
    return Settings(
        workspace=workspace,
        output=tmp_path / "results",
        stable_seconds=0.1,
        retention_enabled=False,
    )


@pytest.fixture
def detector():
    return ShapeDetector()


@pytest.fixture
def service(settings, detector):
    instance = AnalysisService(settings, detector)
    yield instance
    instance.close()


@pytest.fixture
def images(settings):
    frames = []
    for name, x in (("before.jpg", 30), ("after.jpg", 60)):
        frame = np.zeros((200, 300, 3), dtype=np.uint8)
        cv2.rectangle(frame, (x, 40), (x + 30, 100), (255, 255, 255), -1)
        path = settings.workspace / name
        assert cv2.imwrite(str(path), frame)
        frames.append(path)
    return frames


@pytest.fixture
def clip(settings):
    path = settings.workspace / "clip.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 120))
    assert writer.isOpened()
    for x in range(10, 30, 2):
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        cv2.rectangle(frame, (x, 20), (x + 25, 70), (255, 255, 255), -1)
        writer.write(frame)
    writer.release()
    return path
