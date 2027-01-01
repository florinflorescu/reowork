import logging
from collections.abc import Iterator
from typing import Protocol

import numpy as np
from numpy.typing import NDArray

from reowork.config import Settings
from reowork.models import Detection

logger = logging.getLogger(__name__)
Frame = NDArray[np.uint8]


def _torch_module():
    try:
        import torch

        return torch
    except Exception:
        return None


def _is_cuda_device(device: str) -> bool:
    normalized = device.strip().lower()
    return normalized == "cuda" or normalized.startswith("cuda:") or normalized.isdigit()


def resolve_device(configured: str) -> str:
    value = configured.strip()
    lowered = value.lower()
    if lowered == "auto":
        torch = _torch_module()
        if torch is not None and torch.cuda.is_available():
            return "0"
        if (
            torch is not None
            and hasattr(torch.backends, "mps")
            and torch.backends.mps.is_available()
        ):
            return "mps"
        return "cpu"
    if _is_cuda_device(value):
        torch = _torch_module()
        if torch is None or not torch.cuda.is_available():
            logger.warning(
                "Requested device %r requires CUDA, but CUDA is unavailable; falling back to CPU.",
                configured,
            )
            return "cpu"
    return value


def device_info(configured: str) -> dict:
    active = resolve_device(configured)
    torch = _torch_module()
    cuda_available = bool(torch is not None and torch.cuda.is_available())
    gpu_name = None
    compute_capability = None
    if cuda_available and _is_cuda_device(active):
        try:
            index = (
                int(active.split(":")[-1])
                if ":" in active
                else (int(active) if active.isdigit() else 0)
            )
            gpu_name = torch.cuda.get_device_name(index)
            major, minor = torch.cuda.get_device_capability(index)
            compute_capability = f"{major}.{minor}"
        except Exception:
            gpu_name = None
            compute_capability = None
    return {
        "configured": configured,
        "active": active,
        "cuda_available": cuda_available,
        "gpu_name": gpu_name,
        "compute_capability": compute_capability,
    }


def _resolve_half(settings: Settings, active_device: str) -> bool:
    if settings.half is not None:
        return settings.half if _is_cuda_device(active_device) else False
    # Default off on CPU and pre-Turing GPUs (e.g. GTX 1060 sm_61), where FP16 can be slower.
    return False


class Detector(Protocol):
    def detect(self, frame: Frame) -> list[Detection]: ...

    def start_video(self) -> None: ...

    def track(self, frame: Frame) -> list[Detection]: ...


class YoloDetector:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._model = None
        self._tracking_model = None
        self._active_device: str | None = None
        self.inference_options: dict = {}

    @property
    def active_device(self) -> str:
        if self._active_device is None:
            self._active_device = resolve_device(self.settings.device)
        return self._active_device

    def device_info(self) -> dict:
        return device_info(self.settings.device)

    @property
    def model(self):
        if self._model is None:
            from ultralytics import YOLO

            self._model = YOLO(self.settings.model)
        return self._model

    def _options(self):
        device = self.active_device
        options = {
            "conf": self.settings.confidence,
            "imgsz": self.settings.inference_size,
            "device": device,
            "verbose": False,
        }
        if _resolve_half(self.settings, device):
            options["half"] = True
        options.update(self.inference_options)
        return options

    @staticmethod
    def _detections(results) -> Iterator[Detection]:
        for result in results:
            for box in result.boxes:
                coordinates = box.xyxy[0].cpu().tolist()
                yield Detection(
                    label=result.names[int(box.cls[0])],
                    confidence=float(box.conf[0]),
                    bbox=tuple(coordinates),
                    track_id=int(box.id[0]) if box.id is not None else None,
                )

    def detect(self, frame: Frame) -> list[Detection]:
        return list(self._detections(self.model.predict(frame, **self._options())))

    def _reset_tracker(self) -> bool:
        predictor = getattr(self._tracking_model, "predictor", None)
        if predictor is None:
            return True
        trackers = getattr(predictor, "trackers", None)
        if trackers is None:
            return True
        for tracker in trackers:
            reset = getattr(tracker, "reset", None)
            if callable(reset):
                reset()
            else:
                return False
        return True

    def start_video(self) -> None:
        from ultralytics import YOLO

        # Tracking callbacks persist on a YOLO instance; isolate clips and still-image prediction,
        # but reuse the loaded weights across video jobs by resetting tracker state.
        if self._tracking_model is None or not self._reset_tracker():
            self._tracking_model = YOLO(self.settings.model)

    def track(self, frame: Frame) -> list[Detection]:
        if self._tracking_model is None:
            raise RuntimeError("start_video must be called before track")
        return list(
            self._detections(
                self._tracking_model.track(
                    frame, persist=True, tracker="bytetrack.yaml", **self._options()
                )
            )
        )
