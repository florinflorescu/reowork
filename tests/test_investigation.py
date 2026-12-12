import errno
import json
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from reowork.api.app import create_app
from reowork.pipeline import AnalysisService
from reowork.store import Store
from reowork.watcher import DirectoryWatcher

CAPTURE = datetime(2026, 10, 30, 0, 0, 30)


def picture(settings, seconds, x=30, camera="00", folder=""):
    timestamp = (CAPTURE + timedelta(seconds=seconds)).strftime("%Y%m%d%H%M%S")
    path = settings.workspace / folder / f"NVR_{camera}_{timestamp}.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    frame = np.zeros((200, 300, 3), dtype=np.uint8)
    if x is not None:
        cv2.rectangle(frame, (x, 40), (x + 30, 100), (255, 255, 255), -1)
    assert cv2.imwrite(str(path), frame)
    return path


def investigate(service, source):
    return service.wait(service.submit("image", source)["id"])


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="FFmpeg tools not installed",
)
def test_snapshot_video_is_mobile_h264_with_one_second_per_frame_and_cached_detections(
    settings, service, detector
):
    paths = [
        picture(settings, second, 30 + index * 10)
        for index, second in enumerate((-120, -90, -60, -30, 0))
    ]
    for path in paths:
        frame = cv2.resize(cv2.imread(str(path)), (1600, 1000))
        assert cv2.imwrite(str(path), frame)
    source = paths[-1]
    original = investigate(service, source)
    assert original["result"]["investigation"]["video"] is None
    service.set_video_analysis_enabled(False)
    service.set_camera_video_enabled("00", True)
    assert Store(settings.output).video_cameras() == {"00"}
    job = investigate(service, source)
    video = job["result"]["investigation"]["video"]
    assert job["id"] != original["id"]
    assert detector.calls == 5
    assert video["hold_seconds"] == 1
    assert video["duration_seconds"] == 5
    destination = settings.output / job["id"] / "window.mp4"
    assert video["size_bytes"] == destination.stat().st_size > 0
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(destination),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    info = json.loads(probe.stdout)
    assert len(info["streams"]) == 1
    stream = info["streams"][0]
    assert stream["codec_name"] == "h264"
    assert stream["pix_fmt"] == "yuv420p"
    assert stream["width"] == video["width"] == 864
    assert stream["height"] == video["height"] == 540
    assert int(stream["nb_frames"]) == 5
    assert float(info["format"]["duration"]) == pytest.approx(5)
    assert investigate(service, source)["id"] == job["id"]
    service.set_camera_video_enabled("00", False)
    assert investigate(service, source)["id"] == original["id"]
    assert destination.is_file()
    with TestClient(create_app(settings, service)) as client:
        response = client.get(
            f"/api/jobs/{job['id']}/artifacts/window-video", headers={"Range": "bytes=0-31"}
        )
        assert response.status_code == 206
        assert response.headers["content-type"] == "video/mp4"
        assert len(response.content) == 32


def test_snapshot_video_is_opt_in_and_does_not_apply_to_other_image_modes(
    settings, service, monkeypatch
):
    def unexpected(*args):
        raise AssertionError("single, generic, other-camera or explicit images must not encode")

    monkeypatch.setattr("reowork.pipeline.build_snapshot_video", unexpected)
    service.set_camera_video_enabled("00", True)
    source = picture(settings, 0)
    assert investigate(service, source)["result"]["investigation"]["video"] is None
    before = picture(settings, -60)
    explicit = service.wait(service.submit("compare", source, before)["id"])
    assert explicit["result"]["investigation"] is None
    picture(settings, -60, camera="01")
    other = picture(settings, 0, camera="01")
    assert investigate(service, other)["result"]["investigation"]["video"] is None
    generic = settings.workspace / "snapshot.jpg"
    generic.write_bytes(source.read_bytes())
    assert investigate(service, generic)["result"]["investigation"] is None
    gmail = picture(settings, 0, folder="gmail/account")
    assert investigate(service, gmail)["result"]["investigation"] is None


def test_snapshot_video_encoder_failure_is_visible_and_partial_output_is_removed(
    settings, service, monkeypatch
):
    picture(settings, -30)
    source = picture(settings, 0, 60)
    service.set_camera_video_enabled("00", True)

    def fail(command, **kwargs):
        Path(command[-1]).write_bytes(b"partial video")
        return subprocess.CompletedProcess(command, 1, stderr=b"Unknown encoder 'libx264'")

    monkeypatch.setattr("reowork.snapshot_video.find_ffmpeg", lambda: "ffmpeg.exe")
    monkeypatch.setattr("reowork.snapshot_video.subprocess.run", fail)
    job = service.submit("image", source)
    with pytest.raises(RuntimeError, match="Unknown encoder 'libx264'"):
        service.wait(job["id"])
    assert service.store.get(job["id"])["status"] == "failed"
    assert not (settings.output / job["id"] / "window.partial.mp4").exists()
    assert not (settings.output / job["id"] / "window.mp4").exists()


def test_snapshot_video_setting_change_while_queued_is_reported(settings, service, detector):
    picture(settings, -30)
    source = picture(settings, 0, 60)
    gate = threading.Event()
    blocker = service.executor.submit(gate.wait)
    try:
        job = service.submit("image", source)
        service.set_camera_video_enabled("00", True)
    finally:
        gate.set()
    blocker.result(timeout=5)
    with pytest.raises(RuntimeError, match="video setting changed while queued"):
        service.wait(job["id"])
    assert detector.calls == 0


def test_window_includes_all_same_camera_folder_captures_back_to_exactly_600_seconds(
    settings, service, detector
):
    too_old = picture(settings, -601)
    oldest = picture(settings, -600)
    middle = picture(settings, -300, 60)
    source = picture(settings, 0, 90)
    picture(settings, 1)
    picture(settings, -50, camera="01")
    picture(settings, -50, folder="other")
    os.utime(oldest, (time.time() + 10_000, time.time() + 10_000))
    os.utime(too_old, (time.time(), time.time()))
    job = investigate(service, source)
    window = job["result"]["investigation"]
    assert job["kind"] == "image"
    assert job["reference"] == middle.name
    assert window["window_seconds"] == 600
    assert window["window_start"] == "20261029235030"
    assert [frame["source"] for frame in window["snapshots"]] == [
        oldest.name,
        middle.name,
        source.name,
    ]
    assert detector.calls == 3
    assert len(window["steps"]) == 2
    assert all(step["comparison"]["changes"][0]["kind"] == "moved" for step in window["steps"])
    assert len(job["result"]["artifacts"]) == 5


def test_no_earlier_picture_uses_single_frame_and_explicit_comparison_is_unchanged(
    settings, service
):
    older = picture(settings, -601)
    source = picture(settings, 0, 60)
    job = investigate(service, source)
    assert job["reference"] is None
    assert len(job["result"]["investigation"]["snapshots"]) == 1
    assert job["result"]["investigation"]["steps"] == []
    assert job["result"]["comparison"] is None
    explicit = service.wait(service.submit("compare", source, older)["id"])
    assert explicit["result"]["investigation"] is None
    assert explicit["reference"] == older.name
    assert explicit["result"]["comparison"]["changes"][0]["kind"] == "moved"


def test_activity_uses_time_and_annotation_of_actual_change_not_static_window_end(
    settings, service
):
    picture(settings, -120)
    changed = picture(settings, -90, 60)
    picture(settings, -30, 60)
    source = picture(settings, 0, 60)
    job = investigate(service, source)
    assert job["result"]["comparison"]["changes"][0]["kind"] == "unchanged"
    with TestClient(create_app(settings, service)) as client:
        event = client.get("/api/activity?category=people").json()[0]
        assert event["source"] == changed.name
        assert event["captured_at"] == "20261029235900"
        assert event["changes"] == [{"kind": "moved", "label": "person", "count": 1}]
        assert event["artifact"] == "lookback-1"
        assert client.get(f"/api/jobs/{job['id']}/artifacts/{event['artifact']}").status_code == 200
        assert client.get(f"/api/jobs/{job['id']}").json()["source"] == source.name


def test_latest_detection_uses_static_window_end_or_last_detected_snapshot(settings, service):
    picture(settings, -300)
    picture(settings, -60, 60)
    source = picture(settings, 0, 60)
    job = investigate(service, source)
    detection = service.store.camera_detections("people")[0]
    assert detection.source == source.name
    assert detection.artifact == "lookback-2"
    assert detection.detections[0].count == 1
    empty = picture(settings, 30, x=None)
    later = investigate(service, empty)
    detection = service.store.camera_detections("people")[0]
    assert detection.job_id == later["id"]
    assert detection.source == source.name
    assert detection.artifact == "lookback-2"
    with TestClient(create_app(settings, service)) as client:
        assert (
            client.get(f"/api/jobs/{later['id']}/artifacts/{detection.artifact}").status_code == 200
        )
    assert job["result"]["comparison"]["changes"][0]["kind"] == "unchanged"


def test_late_arrival_changes_window_fingerprint_and_only_new_snapshot_needs_inference(
    settings, service, detector
):
    picture(settings, -120)
    picture(settings, -30, 60)
    source = picture(settings, 0, 60)
    initial = investigate(service, source)
    assert detector.calls == 3
    assert investigate(service, source)["id"] == initial["id"]
    late = picture(settings, -60, 45)
    updated = investigate(service, source)
    assert updated["id"] != initial["id"]
    assert detector.calls == 4
    assert updated["result"]["investigation"]["snapshots"][1]["source"] == late.name
    old_annotation = settings.output / initial["id"] / "lookback-2.jpg"
    new_annotation = settings.output / updated["id"] / "lookback-3.jpg"
    assert old_annotation.samefile(new_annotation)
    service.close()
    restarted = AnalysisService(settings, detector)
    try:
        assert investigate(restarted, source)["id"] == updated["id"]
        newest = picture(settings, 5, 65)
        assert len(investigate(restarted, newest)["result"]["investigation"]["snapshots"]) == 5
        assert detector.calls == 5
    finally:
        restarted.close()


def test_ten_minute_window_does_not_reuse_two_minute_job_but_reuses_snapshot_detections(
    settings, service, detector, monkeypatch
):
    earliest = picture(settings, -300)
    picture(settings, -60, 60)
    source = picture(settings, 0, 90)
    with monkeypatch.context() as previous:
        previous.setattr("reowork.investigation.LOOKBACK_SECONDS", 120)
        previous.setattr("reowork.pipeline.LOOKBACK_SECONDS", 120)
        old = investigate(service, source)
    assert old["result"]["investigation"]["window_seconds"] == 120
    assert detector.calls == 2
    new = investigate(service, source)
    assert new["id"] != old["id"]
    assert new["result"]["investigation"]["window_seconds"] == 600
    assert new["result"]["investigation"]["snapshots"][0]["source"] == earliest.name
    assert detector.calls == 3
    assert service.store.get(old["id"])["result"]["investigation"]["window_seconds"] == 120


def test_masks_apply_to_every_snapshot_and_invalidate_detection_cache(settings, service, detector):
    picture(settings, -120)
    picture(settings, -30, 60)
    source = picture(settings, 0, 90)
    initial = investigate(service, source)
    pixels = np.zeros((200, 300), dtype=np.uint8)
    pixels[:, :150] = 255
    ok, encoded = cv2.imencode(".png", pixels)
    assert ok
    service.masks.save("00", encoded.tobytes())
    masked = investigate(service, source)
    assert detector.calls == 6
    assert masked["id"] != initial["id"]
    assert all(not frame["detections"] for frame in masked["result"]["investigation"]["snapshots"])
    assert all(
        not step["comparison"]["changes"] for step in masked["result"]["investigation"]["steps"]
    )
    assert service.store.get(initial["id"])["result"] == initial["result"]
    service.masks.delete("00")
    assert investigate(service, source)["id"] == initial["id"]


def test_changed_context_image_while_queued_fails_instead_of_using_stale_context(
    settings, service, detector
):
    before = picture(settings, -60)
    source = picture(settings, 0, 60)
    gate = threading.Event()
    blocker = service.executor.submit(gate.wait)
    try:
        job = service.submit("image", source)
        before.write_bytes(before.read_bytes() + b"changed")
    finally:
        gate.set()
    blocker.result(timeout=5)
    with pytest.raises(RuntimeError, match="changed while queued"):
        service.wait(job["id"])
    assert detector.calls == 0


def test_late_picture_looks_back_from_its_own_capture_never_forward(settings, service):
    oldest = picture(settings, -150)
    picture(settings, 0, 90)
    late = picture(settings, -60, 60)
    window = investigate(service, late)["result"]["investigation"]
    assert [frame["source"] for frame in window["snapshots"]] == [oldest.name, late.name]


def test_new_upload_uses_existing_context_without_separate_context_jobs(settings, service):
    before = picture(settings, -60)
    source = picture(settings, 0, 60)
    watcher = DirectoryWatcher(settings, service)
    watcher.notice(source)
    watcher.drain(time.monotonic() + 1)
    jobs = service.store.recent()
    assert len(jobs) == 1
    assert [frame["source"] for frame in jobs[0]["result"]["investigation"]["snapshots"]] == [
        before.name,
        source.name,
    ]


def test_gmail_and_generic_images_stay_standalone(settings, service):
    picture(settings, -60, folder="gmail/account")
    source = picture(settings, 0, folder="gmail/account")
    assert investigate(service, source)["result"]["investigation"] is None
    generic = settings.workspace / "snapshot.jpg"
    generic.write_bytes(source.read_bytes())
    assert investigate(service, generic)["result"]["investigation"] is None


def test_corrupt_context_image_fails_visibly_instead_of_ignoring_part_of_window(settings, service):
    before = picture(settings, -60)
    source = picture(settings, 0, 60)
    before.write_bytes(b"not an image")
    with pytest.raises(RuntimeError, match=before.name):
        investigate(service, source)


def test_lookback_alias_cannot_mix_other_camera_or_folder(settings, service):
    other_camera = picture(settings, -60, camera="01")
    other_folder = picture(settings, -30, folder="other")
    (settings.workspace / other_camera.name.replace("NVR_01_", "NVR_00_")).symlink_to(other_camera)
    (settings.workspace / other_folder.name).symlink_to(other_folder)
    source = picture(settings, 0)
    window = investigate(service, source)["result"]["investigation"]
    assert [frame["source"] for frame in window["snapshots"]] == [source.name]


def test_unsupported_snapshot_hardlinks_copy_annotations_and_log_warning(
    settings, service, monkeypatch, caplog
):
    def unsupported(*args, **kwargs):
        raise OSError(errno.EPERM, "hard links not permitted")

    monkeypatch.setattr(Path, "hardlink_to", unsupported)
    picture(settings, -60)
    source = picture(settings, 0, 60)
    job = investigate(service, source)
    assert (settings.output / job["id"] / "lookback-1.jpg").stat().st_size > 0
    assert "Snapshot hard links unavailable" in caplog.text
