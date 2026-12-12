import os
import shutil
from pathlib import Path

import cv2
import pytest

from reowork.detector import YoloDetector


@pytest.mark.model
@pytest.mark.skipif(
    not os.getenv("REOWORK_TEST_MODEL"), reason="set REOWORK_TEST_MODEL to local weights"
)
def test_real_yolo_detection_tracking_and_clip_isolation(settings):
    import ultralytics

    settings.model = os.environ["REOWORK_TEST_MODEL"]
    settings.confidence = 0.25
    detector = YoloDetector(settings)
    frame = cv2.imread(str(Path(ultralytics.__file__).parent / "assets" / "bus.jpg"))
    still = detector.detect(frame)
    assert any(d.label == "bus" for d in still)
    assert any(d.label == "person" for d in still)
    for _ in range(2):
        detector.start_video()
        tracked = detector.track(frame)
        assert any(d.track_id == 1 for d in tracked)
        detector.track(frame)
        assert all(d.track_id is None for d in detector.detect(frame))


@pytest.mark.model
@pytest.mark.skipif(
    not os.getenv("REOWORK_TEST_MODEL") or shutil.which("ffmpeg") is None,
    reason="local weights and ffmpeg required",
)
def test_real_model_end_to_end_image_comparison_and_video(settings):
    import ultralytics

    from reowork.pipeline import AnalysisService

    settings.model = os.environ["REOWORK_TEST_MODEL"]
    frame = cv2.imread(str(Path(ultralytics.__file__).parent / "assets" / "bus.jpg"))
    frame = cv2.resize(frame, (320, 426))
    source = settings.workspace / "courtyard.jpg"
    assert cv2.imwrite(str(source), frame)
    clip = settings.workspace / "courtyard.avi"
    writer = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"MJPG"), 5, (320, 426))
    assert writer.isOpened()
    for _ in range(3):
        writer.write(frame)
    writer.release()
    service = AnalysisService(settings)
    try:
        image = service.wait(service.submit("image", source)["id"])
        assert image["result"]["detections"]
        comparison = service.wait(service.submit("compare", source, source)["id"])
        assert all(c["kind"] == "unchanged" for c in comparison["result"]["comparison"]["changes"])
        video = service.wait(service.submit("video", clip)["id"])
        assert video["result"]["frame_count"] == 3
        assert video["result"]["tracks"]
        assert (settings.output / video["id"] / "annotated.mp4").is_file()
    finally:
        service.close()


@pytest.mark.model
@pytest.mark.skipif(
    not (os.getenv("REOWORK_TEST_MODEL") and os.getenv("REOWORK_TEST_COURTYARD")),
    reason="local weights and private courtyard fixture required",
)
def test_courtyard_cat_is_detected_by_full_pipeline(settings):
    from reowork.pipeline import AnalysisService

    settings.model = os.environ["REOWORK_TEST_MODEL"]
    source = Path(os.environ["REOWORK_TEST_COURTYARD"])
    destination = settings.workspace / "p1.jpg"
    shutil.copyfile(source, destination)
    service = AnalysisService(settings)
    try:
        result = service.wait(service.submit("image", destination)["id"])["result"]
        height, width = cv2.imread(str(destination)).shape[:2]
        cats = [d for d in result["detections"] if d["label"] == "cat"]
        assert len(cats) == 1
        cat = cats[0]
        assert cat["confidence"] >= settings.confidence
        x1, y1, x2, y2 = cat["bbox"]
        # Human-reviewed location of the cat, not just an arbitrary cat prediction.
        assert 0.55 < (x1 + x2) / (2 * width) < 0.65
        assert 0.55 < (y1 + y2) / (2 * height) < 0.75
        assert (settings.output / result["id"] / "annotated.jpg").is_file()
    finally:
        service.close()
