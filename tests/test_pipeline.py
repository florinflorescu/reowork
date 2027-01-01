import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from reowork import pipeline
from reowork.config import Settings, load_settings
from reowork.pipeline import AnalysisService


def test_pipeline_outputs_sqlite_and_cache(service, settings, images, detector):
    before, after = images
    job = service.submit("compare", after, before)
    completed = service.wait(job["id"])
    assert completed["status"] == "completed"
    assert completed["result"]["comparison"]["changes"][0]["kind"] == "moved"
    result_path = settings.output / job["id"]
    assert (result_path / "annotated.jpg").is_file()
    assert json.loads((result_path / "result.json").read_text())["reference"] == before.name
    calls = detector.calls
    assert service.submit("compare", after, before)["id"] == job["id"]
    assert detector.calls == calls
    with service.store.connection() as db:
        assert db.execute("SELECT count(*) FROM changes").fetchone()[0] == 1

    # Cache survives restarting the service and output deletion invalidates it.
    service.close()
    restarted = AnalysisService(settings, detector)
    try:
        assert restarted.submit("compare", after, before)["id"] == job["id"]
        (result_path / "annotated.jpg").unlink()
        new_job = restarted.submit("compare", after, before)
        assert new_job["id"] != job["id"]
        restarted.wait(new_job["id"])
    finally:
        restarted.close()


def test_failed_job_is_visible_and_retryable(service, settings):
    path = settings.workspace / "broken.jpg"
    path.write_bytes(b"not an image")
    job = service.submit("image", path)
    with pytest.raises(RuntimeError, match="cannot decode image"):
        service.wait(job["id"])
    assert service.store.get(job["id"])["status"] == "failed"
    assert service.submit("image", path)["id"] != job["id"]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_video_tracking_outputs_browser_playable_mp4(service, clip, settings, detector):
    job = service.submit("video", clip)
    result = service.wait(job["id"])["result"]
    assert result["frame_count"] == 10
    assert len(result["tracks"]) == 1
    assert result["tracks"][0]["track_id"] == 1
    assert result["tracks"][0]["displacement"][0] > 10
    assert detector.starts == 1
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name,pix_fmt",
            "-of",
            "json",
            str(settings.output / job["id"] / "annotated.mp4"),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    stream = json.loads(probe.stdout)["streams"][0]
    assert stream == {"codec_name": "h264", "pix_fmt": "yuv420p"}


def test_config_paths_relative_to_config_file(tmp_path):
    (tmp_path / "config.yaml").write_text("workspace: media\noutput: results\n")
    config = load_settings(tmp_path / "config.yaml")
    assert config.workspace == tmp_path / "media"
    with pytest.raises(ValueError, match="reference_image"):
        Settings(workspace=tmp_path / "media", reference_mode="fixed")
    with pytest.raises(ValueError, match="must not equal or contain"):
        Settings(workspace=tmp_path / "media", output=tmp_path)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_utf8_config_with_optional_bom_under_windows_default_encoding(
    tmp_path, monkeypatch, encoding
):
    path = tmp_path / "config.yaml"
    path.write_text("# Configuration\nworkspace: cam\u00e9ra\noutput: results\n", encoding=encoding)
    original_open = Path.open

    def windows_open(selected, *args, **kwargs):
        if selected == path:
            kwargs.setdefault("encoding", "cp1252")
        return original_open(selected, *args, **kwargs)

    monkeypatch.setattr(Path, "open", windows_open)
    config = load_settings(path)
    assert config.workspace == tmp_path / "cam\u00e9ra"
    assert config.output == tmp_path / "results"


def test_restart_marks_interrupted_jobs_failed(service):
    service.store.create("interrupted", "fingerprint", "image", "file.jpg", None)
    service.store.recover()
    assert service.store.get("interrupted")["status"] == "failed"


def test_compare_reuses_cached_snapshot_detections_and_prunes_finished_jobs(
    service, settings, images, detector
):
    before, after = images
    first = service.wait(service.submit("image", before)["id"])
    assert first["status"] == "completed"
    calls_after_before = detector.calls
    assert service.futures == {}
    assert service.job_inputs == {}
    assert service.cancel_events == {}

    second = service.wait(service.submit("compare", after, before)["id"])
    assert second["status"] == "completed"
    # Only the new `after` image should trigger detection; `before` came from cache.
    assert detector.calls == calls_after_before + 1
    assert service.futures == {}
    assert service.job_inputs == {}
    assert service.cancel_events == {}


@pytest.mark.parametrize(
    ("kind", "phase"),
    [
        ("image", "detection"),
        ("compare", "detection"),
        ("compare", "reference"),
        ("image", "report"),
        ("compare", "report"),
    ],
)
def test_running_job_cancellation_prevents_completion(
    service, images, detector, monkeypatch, kind, phase
):
    started = threading.Event()
    release = threading.Event()
    detect = detector.detect
    save_report = pipeline.save_report

    def block():
        started.set()
        assert release.wait(5)

    def blocking_detect(frame):
        detections = detect(frame)
        if phase == "detection" or (phase == "reference" and detector.calls == 2):
            block()
        return detections

    def blocking_report(*args):
        block()
        return save_report(*args)

    monkeypatch.setattr(detector, "detect", blocking_detect)
    if phase == "report":
        monkeypatch.setattr(pipeline, "save_report", blocking_report)
    before, after = images
    job = service.submit(kind, after, before if kind == "compare" else None)
    try:
        assert started.wait(5)
        assert service.cancel(job["id"])["status"] == "cancelling"
    finally:
        release.set()
    with pytest.raises(RuntimeError, match="Cancelled by user"):
        service.wait(job["id"])
    cancelled = service.store.get(job["id"])
    assert cancelled["status"] == "cancelled"
    assert cancelled["result"] is None
    assert detector.calls == (1 if phase == "detection" or kind == "image" else 2)
    assert service.futures == {}
    assert service.job_inputs == {}
    assert service.cancel_events == {}


def test_source_changes_while_queued_is_not_processed(service, images, detector):
    import threading

    gate = threading.Event()
    blocker = service.executor.submit(gate.wait)
    job = service.submit("image", images[0])
    images[0].write_bytes(b"changed")
    gate.set()
    blocker.result(timeout=5)
    with pytest.raises(RuntimeError, match="changed while queued"):
        service.wait(job["id"])
    assert detector.calls == 0


def test_unsupported_types_are_rejected(service, settings):
    path = settings.workspace / "file.txt"
    path.write_text("text")
    with pytest.raises(ValueError, match="unsupported"):
        service.submit("image", path)


def test_changing_inference_size_does_not_reuse_old_empty_result(service, images, detector):
    detector.detect = lambda frame: []
    previous = service.wait(service.submit("image", images[0])["id"])
    assert previous["result"]["detections"] == []
    service.settings.inference_size = 1536
    current = service.submit("image", images[0])
    assert current["id"] != previous["id"]
    service.wait(current["id"])


def test_disabling_videos_blocks_queued_video_but_keeps_image_cache(
    service, clip, images, detector
):
    import threading

    image = service.wait(service.submit("image", images[0])["id"])
    gate = threading.Event()
    blocker = service.executor.submit(gate.wait)
    try:
        video = service.submit("video", clip)
        service.set_video_analysis_enabled(False)
    finally:
        gate.set()
    blocker.result(timeout=5)
    with pytest.raises(RuntimeError, match="Video analysis is disabled"):
        service.wait(video["id"])
    assert detector.starts == 0
    assert clip.is_file()
    assert service.submit("image", images[0])["id"] == image["id"]


def test_video_setting_save_error_does_not_change_live_setting(service, monkeypatch):
    def fail(enabled):
        raise OSError("disk full")

    monkeypatch.setattr(service.store, "set_video_analysis_enabled", fail)
    with pytest.raises(OSError, match="disk full"):
        service.set_video_analysis_enabled(False)
    assert service.settings.analyze_videos is True


@pytest.mark.parametrize("host", ["*.example.com", "http://192.168.68.68", "192.168.68.68:8000"])
def test_network_settings_reject_partial_wildcards_and_non_host_values(settings, host):
    with pytest.raises(ValueError, match="allowed_hosts"):
        Settings(workspace=settings.workspace, output=settings.output, allowed_hosts=[host])


def test_network_settings_do_not_invalidate_analysis_cache(service, images):
    original = service.wait(service.submit("image", images[0])["id"])
    service.settings.listen_host = "0.0.0.0"
    service.settings.allowed_hosts = ["192.168.68.68"]
    assert service.submit("image", images[0])["id"] == original["id"]
