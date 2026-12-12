from collections.abc import Iterator
from typing import Protocol

import numpy as np
from numpy.typing import NDArray

from reowork.config import Settings
from reowork.models import Detection

Frame = NDArray[np.uint8]


class Detector(Protocol):
    def detect(self, frame: Frame) -> list[Detection]: ...

    def start_video(self) -> None: ...

    def track(self, frame: Frame) -> list[Detection]: ...


class YoloDetector:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._model = None
        self._tracking_model = None

    @property
    def model(self):
        if self._model is None:
            from ultralytics import YOLO

            self._model = YOLO(self.settings.model)
        return self._model

    def _options(self):
        return {
            "conf": self.settings.confidence,
            "imgsz": self.settings.inference_size,
            "device": self.settings.device,
            "verbose": False,
        }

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

    def start_video(self) -> None:
        from ultralytics import YOLO

        # Tracking callbacks persist on a YOLO instance; isolate clips and still-image prediction.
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
