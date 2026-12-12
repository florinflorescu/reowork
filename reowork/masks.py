import hashlib
import logging
import re
import struct
import threading
from dataclasses import dataclass
from pathlib import Path, PurePath

import cv2
import numpy as np

from reowork.files import camera_capture, durable_write, sync_directory
from reowork.models import Detection

logger = logging.getLogger(__name__)
MAX_MASK_BYTES = 4 * 1024 * 1024
MAX_MASK_PIXELS = 16_000_000
MAX_MASK_SIDE = 8192


def validate_camera(camera: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", camera):
        raise ValueError("camera ID must be 1-64 letters, numbers or hyphens")
    return camera


def mask_camera(path: PurePath) -> str | None:
    if path.parts and path.parts[0].lower() == "gmail":
        return None
    camera, _ = camera_capture(path)
    if camera is None or not re.fullmatch(r"[A-Za-z0-9-]{1,64}", camera):
        return None
    return camera


@dataclass(frozen=True)
class Mask:
    png: bytes
    pixels: np.ndarray

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.png).hexdigest()


def decode_mask(content: bytes) -> Mask:
    if len(content) > MAX_MASK_BYTES:
        raise ValueError("mask PNG must be at most 4 MB")
    if len(content) < 33 or content[:8] != b"\x89PNG\r\n\x1a\n" or content[12:16] != b"IHDR":
        raise ValueError("mask must be a valid PNG")
    width, height = struct.unpack(">II", content[16:24])
    if (
        not width
        or not height
        or max(width, height) > MAX_MASK_SIDE
        or width * height > MAX_MASK_PIXELS
    ):
        raise ValueError("mask exceeds maximum dimensions (8192 per side, 16 million pixels)")
    try:
        pixels = cv2.imdecode(np.frombuffer(content, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    except cv2.error as exc:
        raise ValueError("mask must be a decodable PNG") from exc
    if pixels is None or pixels.shape[:2] != (height, width):
        raise ValueError("mask must be a decodable PNG")
    if pixels.dtype != np.uint8:
        raise ValueError("mask must be an 8-bit PNG")
    if pixels.ndim == 3:
        if pixels.shape[2] == 4 and np.any(pixels[:, :, 3] != 255):
            raise ValueError("mask must be opaque: white ignores, black includes")
        pixels = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
    pixels = np.where(pixels >= 128, 255, 0).astype(np.uint8)
    if not pixels.any():
        raise ValueError("mask is empty; paint a zone or delete the saved mask")
    ok, encoded = cv2.imencode(".png", pixels)
    if not ok:
        raise RuntimeError("could not encode mask PNG")
    return Mask(encoded.tobytes(), pixels)


class MaskStore:
    def __init__(self, output: Path):
        self.directory = output / "masks"
        self.lock = threading.RLock()

    def _path(self, camera: str) -> Path:
        # Hex preserves case-sensitive camera IDs even on Windows, avoiding reserved names.
        return self.directory / f"camera-{validate_camera(camera).encode().hex()}.png"

    def get(self, camera: str) -> Mask | None:
        with self.lock:
            path = self._path(camera)
            try:
                content = path.read_bytes()
            except FileNotFoundError:
                return None
            return decode_mask(content)

    def save(self, camera: str, content: bytes) -> Mask:
        path = self._path(camera)
        mask = decode_mask(content)
        with self.lock:
            durable_write(path, mask.png)
        logger.info("Saved detection mask for camera %s", camera)
        return mask

    def delete(self, camera: str):
        with self.lock:
            path = self._path(camera)
            if path.exists():
                path.unlink()
                sync_directory(self.directory)
        logger.info("Deleted detection mask for camera %s", camera)

    def list(self) -> list[str]:
        with self.lock:
            cameras = []
            for path in self.directory.glob("camera-*.png"):
                camera = bytes.fromhex(path.stem.removeprefix("camera-")).decode("ascii")
                cameras.append(validate_camera(camera))
            return sorted(cameras)


def filter_detections(
    detections: list[Detection], mask: Mask | None, frame_size: tuple[int, int]
) -> list[Detection]:
    if mask is None:
        return detections
    width, height = frame_size
    mh, mw = mask.pixels.shape
    kept = []
    for detection in detections:
        x1, y1, x2, y2 = detection.bbox
        x = min(mw - 1, max(0, int((x1 + x2) / 2 * mw / width)))
        y = min(mh - 1, max(0, int((y1 + y2) / 2 * mh / height)))
        if mask.pixels[y, x] == 0:
            kept.append(detection)
    return kept
