from types import SimpleNamespace

import numpy as np

from reowork import detector as detector_module
from reowork.detector import YoloDetector, resolve_device


class RecordingModel:
    def __init__(self):
        self.calls = []
        self.resets = 0
        self.predictor = SimpleNamespace(trackers=[SimpleNamespace(reset=self._record_reset)])

    def _record_reset(self):
        self.resets += 1

    def predict(self, frame, **options):
        self.calls.append(options)
        return [SimpleNamespace(boxes=[])]

    def track(self, frame, **options):
        self.calls.append(options)
        return [SimpleNamespace(boxes=[])]


def test_configured_resolution_and_confidence_reach_image_and_video_inference(settings):
    settings.inference_size = 1536
    settings.confidence = 0.55
    detector = YoloDetector(settings)
    model = RecordingModel()
    detector._model = model
    detector._tracking_model = model
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    detector.detect(frame)
    detector.track(frame)
    assert len(model.calls) == 2
    for options in model.calls:
        assert options["imgsz"] == 1536
        assert options["conf"] == 0.55


def test_resolve_device_auto_and_cuda_fallback(monkeypatch):
    fake_cuda = SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: True),
        backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: False)),
    )
    monkeypatch.setattr(detector_module, "_torch_module", lambda: fake_cuda)
    assert resolve_device("auto") == "0"
    assert resolve_device("cuda") == "cuda"

    fake_cpu = SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: False),
        backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: False)),
    )
    monkeypatch.setattr(detector_module, "_torch_module", lambda: fake_cpu)
    assert resolve_device("auto") == "cpu"
    assert resolve_device("0") == "cpu"


def test_start_video_reuses_loaded_tracking_model_when_tracker_resets(settings):
    detector = YoloDetector(settings)
    model = RecordingModel()
    detector._tracking_model = model
    detector.start_video()
    assert detector._tracking_model is model
    assert model.resets == 1
