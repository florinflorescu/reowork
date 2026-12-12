from types import SimpleNamespace

import numpy as np

from reowork.detector import YoloDetector


class RecordingModel:
    def __init__(self):
        self.calls = []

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
