import os
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from reowork.api.app import create_app
from reowork.config import Settings
from reowork.pipeline import AnalysisService, QueueFullError
from reowork.retention import clean_old_files
from reowork.watcher import DirectoryWatcher


def test_source_selection_validates_and_persists(settings, service, tmp_path):
    source = tmp_path / "new-camera"
    source.mkdir()
    with TestClient(create_app(settings, service)) as client:
        for path in (tmp_path / "missing", settings.output, os.path.expanduser("~")):
            response = client.patch("/api/config", json={"workspace": str(path)})
            assert response.status_code == 400
        response = client.patch(
            "/api/config", json={"workspace": str(source), "setup_complete": True}
        )
        assert response.status_code == 200
        assert response.json()["workspace_path"] == str(source)
        assert response.json()["setup_complete"] is True
        folders = client.get("/api/source-folders", params={"path": str(tmp_path)}).json()
        assert str(source) in [folder["path"] for folder in folders["folders"]]
    restarted = AnalysisService(
        Settings(workspace=tmp_path / "original", output=settings.output), service.detector
    )
    try:
        assert restarted.settings.workspace == source
        assert restarted.settings.setup_complete is True
    finally:
        restarted.close()


def test_source_retention_requires_confirmation_and_preview_never_deletes(settings, service):
    picture = settings.workspace / "old.jpg"
    picture.write_bytes(b"original")
    old = (datetime.now(UTC) - timedelta(days=5)).timestamp()
    os.utime(picture, (old, old))
    with TestClient(create_app(settings, service)) as client:
        assert client.get("/api/retention/preview").json()["pictures"] == 0
        preview = client.get(
            "/api/retention/preview", params={"source_enabled": True, "source_days": 3}
        ).json()
        assert preview["pictures"] == 1
        assert str(picture) in preview["sample_paths"]
        assert picture.exists()
        assert settings.source_retention_enabled is False
        rejected = client.patch("/api/config", json={"source_retention_enabled": True})
        assert rejected.status_code == 400
        assert picture.exists()
        # Confirm an age that keeps this picture: enabling cleanup starts the scheduler.
        accepted = client.patch(
            "/api/config",
            json={
                "source_retention_enabled": True,
                "source_retention_days": 30,
                "confirm_source_deletion": True,
            },
        )
        assert accepted.status_code == 200
        assert client.app.state.cleanup is not None
        assert picture.exists()


def test_artifact_retention_preserves_original_source(settings, service, images):
    completed = service.wait(service.submit("image", images[0])["id"])
    settings.retention_enabled = True
    with service.store.connection() as db:
        db.execute("UPDATE jobs SET created_at='2000-01-01T00:00:00.000Z'")
    counts = clean_old_files(settings, service.store, set(), set())
    assert counts["jobs"] == 1 and counts["pictures"] == 0
    assert service.store.get(completed["id"]) is None
    assert images[0].exists()


def test_source_retention_only_preserves_analysis_artifacts(settings, service, images):
    completed = service.wait(service.submit("image", images[0])["id"])
    settings.source_retention_enabled = True
    old = (datetime.now(UTC) - timedelta(days=5)).timestamp()
    os.utime(images[0], (old, old))
    with service.store.connection() as db:
        db.execute("UPDATE jobs SET created_at='2000-01-01T00:00:00.000Z'")
    counts = clean_old_files(settings, service.store, set(), set())
    assert counts["pictures"] == 1 and counts["jobs"] == counts["artifacts"] == 0
    assert service.store.get(completed["id"])["status"] == "completed"
    assert (settings.output / completed["id"] / "annotated.jpg").exists()


def test_bounded_admission_and_prompt_queued_cancellation(settings, service, images):
    settings.queue_capacity = 1
    gate = threading.Event()
    blocker = service.executor.submit(gate.wait)
    try:
        job = service.submit("image", images[0])
        with pytest.raises(QueueFullError, match="queue is full"):
            service.submit("image", images[1])
        assert len(service.store.recent()) == 1
        assert service.queue_info() == {"queued": 1, "running": 0, "capacity": 1}
        assert service.cancel(job["id"])["status"] == "cancelled"
        assert service.queue_depth() == 0
        with pytest.raises(RuntimeError, match="Cancelled by user"):
            service.wait(job["id"])
        replacement = service.submit("image", images[1])
    finally:
        gate.set()
    blocker.result(timeout=5)
    assert service.wait(replacement["id"])["status"] == "completed"


def test_api_queue_rejection_is_actionable(settings, service, images):
    settings.queue_capacity = 1
    gate = threading.Event()
    blocker = service.executor.submit(gate.wait)
    try:
        service.submit("image", images[0])
        with TestClient(create_app(settings, service)) as client:
            response = client.post("/api/analyze/image", json={"path": images[1].name})
            assert response.status_code == 429
            assert response.headers["retry-after"] == "2"
            gate.set()
    finally:
        gate.set()
    blocker.result(timeout=5)


def test_watcher_retries_with_backoff_and_reports_exhaustion(settings, service, images):
    watcher = DirectoryWatcher(settings, service)
    watcher.notice(images[0])
    attempts = []

    def temporary_failure(path):
        attempts.append(path)
        if len(attempts) < 3:
            raise OSError("network temporarily unavailable")

    watcher._process = temporary_failure
    now = time.monotonic() + 1
    watcher.drain(now)
    assert len(attempts) == 1 and images[0] in watcher.pending
    assert "temporarily unavailable" in watcher.error
    watcher.drain(now + 1)
    assert len(attempts) == 1
    watcher.drain(now + 2)
    watcher.drain(now + 6)
    assert len(attempts) == 3
    assert watcher.pending == {} and watcher.error is None
    settings.watcher_max_retries = 0
    watcher._process = lambda path: (_ for _ in ()).throw(OSError("permanent failure"))
    watcher.notice(images[1])
    watcher.drain(now + 10)
    assert watcher.pending == {}
    assert "permanent failure" in service.last_error


def test_generic_camera_profile_mapping_filters_and_freshness(settings, service, images):
    folder = settings.workspace / "yard"
    folder.mkdir()
    for image in images:
        (folder / image.name).write_bytes(image.read_bytes())
    with TestClient(create_app(settings, service)) as client:
        created = client.patch(
            "/api/cameras/yard",
            json={
                "name": "Yard",
                "source_folder": "yard",
                "timezone": "Europe/Bucharest",
                "profile": "fast",
                "confidence": 0.5,
                "categories": ["people"],
                "tile_size": 0,
            },
        )
        assert created.status_code == 200
        assert service.profile_options(folder / images[0].name)["inference_size"] == 640
        job = service.wait(service.submit("image", folder / images[0].name)["id"])
        history = client.get("/api/cameras/yard/analyses").json()["items"]
        assert history[0]["id"] == job["id"]
        assert history[0]["capture_time_source"] == "file_mtime"
        assert history[0]["timezone"] == "Europe/Bucharest"
        assert history[0]["artifact"] == "annotated"
        detections = client.get("/api/detections", params={"category": "people"}).json()
        assert detections[0]["camera_id"] == "yard"
        cameras = client.get("/api/cameras").json()
        assert cameras[0]["status"] == "healthy"
        assert cameras[0]["last_received_at"] and cameras[0]["last_analyzed_at"]
        health = client.get("/api/health").json()
        assert health["source"]["accessible"] is True
        assert health["source"]["last_analyzed_at"]
        assert health["queue"]["running"] == 0
        assert client.patch("/api/cameras/other", json={"source_folder": "yard"}).status_code == 400
        assert client.patch("/api/cameras/other", json={"source_folder": ""}).status_code == 400
        assert client.patch("/api/cameras/other", json={"source_folder": "../"}).status_code == 400
        assert client.patch("/api/cameras/other", json={"name": "No mapping"}).status_code == 404
        assert client.patch("/api/cameras/yard", json={"timezone": "not/a/zone"}).status_code == 422


def test_history_filters_and_library_pagination(settings, service, images):
    for day in ("20261030", "20261031"):
        path = settings.workspace / f"NVR_00_{day}120000.jpg"
        path.write_bytes(images[0].read_bytes())
        service.wait(service.submit("image", path)["id"])
    with TestClient(create_app(settings, service)) as client:
        rows = client.get(
            "/api/cameras/00/analyses",
            params={
                "start": "2026-10-31",
                "end": "2026-10-31",
                "category": "people",
                "status": "completed",
            },
        ).json()["items"]
        assert len(rows) == 1 and "20261031" in rows[0]["source"]
        assert (
            client.get(
                "/api/cameras/00/analyses",
                params={
                    "category": "vehicles",
                },
            ).json()["items"]
            == []
        )
        assert (
            client.get(
                "/api/cameras/00/analyses",
                params={
                    "changes_only": True,
                },
            ).json()["items"]
            == []
        )
        assert (
            client.get(
                "/api/cameras/00/analyses",
                params={
                    "start": "2026-10-31",
                    "end": "2026-10-30",
                },
            ).status_code
            == 400
        )
        first = client.get("/api/tree", params={"search": "NVR_", "limit": 1}).json()
        assert first["total"] == 2 and first["next_cursor"]
        second = client.get(
            "/api/tree",
            params={
                "search": "NVR_",
                "limit": 1,
                "cursor": first["next_cursor"],
            },
        ).json()
        assert first["entries"][0]["name"] != second["entries"][0]["name"]
        assert second["next_cursor"] is None
        assert client.get("/api/tree", params={"cursor": "-1"}).status_code == 400


def test_generic_startup_scan_and_recent_priority_are_bounded(settings, service, images):
    settings.watcher_max_pending = 1
    service.store.set_camera_profile("yard", {"source_folder": ""})
    watcher = DirectoryWatcher(settings, service)
    watcher.scan_recent()
    assert len(watcher.pending) == 1
    assert "pending limit reached" in watcher.error
    assert service.store.deferred_count(settings.workspace) == 1
    watcher.drain(time.monotonic() + 1)
    assert len(watcher.pending) == 1
    watcher.drain(time.monotonic() + 2)
    assert len(service.store.recent()) == 2
    assert all(job["status"] == "completed" for job in service.store.recent())
    assert watcher.pending == {}
    watcher.scan_recent()
    assert watcher.pending == {}


def test_tiled_inference_preserves_coordinates_and_limits_tiles(settings, service, images):
    import numpy as np

    settings.confidence = 0.5
    service.store.set_camera_profile("yard", {"source_folder": "", "tile_size": 320})
    result = service.wait(service.submit("image", images[0])["id"])["result"]
    assert len(result["detections"]) == 1
    left, top, right, bottom = result["detections"][0]["bbox"]
    assert left < right and top < bottom
    with pytest.raises(ValueError, match="64 tiles"):
        service._detect_frame(
            np.zeros((4000, 4000, 3), dtype=np.uint8), {"tile_size": 320, "confidence": 0.5}
        )


def test_encoder_health_caches_probe_and_refreshes_configuration(service, monkeypatch):
    probes = []
    monkeypatch.setattr("reowork.pipeline.find_ffmpeg", lambda: __file__)
    monkeypatch.setattr(
        "reowork.pipeline.probe_encoder", lambda executable, encoder: probes.append(encoder)
    )
    assert service.encoder_health()["active"] == "libx264"
    assert service.encoder_health()["available"] is True
    assert probes == ["libx264"]
    service.settings.video_encoder = "auto"
    assert service.encoder_health()["active"] == "h264_nvenc"
    assert probes == ["libx264", "h264_nvenc"]

    def unavailable(executable, encoder):
        raise RuntimeError("encoder missing")

    monkeypatch.setattr("reowork.pipeline.probe_encoder", unavailable)
    service.settings.video_encoder = "libx264"
    health = service.encoder_health()
    assert health["available"] is False and health["error"] == "encoder missing"


def test_old_generic_startup_does_not_refresh_camera_receipt(settings, service, images):
    source = settings.workspace / "yard"
    source.mkdir()
    picture = source / "snapshot.jpg"
    picture.write_bytes(images[0].read_bytes())
    stale = datetime.now(UTC) - timedelta(hours=2)
    os.utime(picture, (stale.timestamp(), stale.timestamp()))
    service.store.set_camera_profile("yard", {"source_folder": "yard"})
    watcher = DirectoryWatcher(settings, service)
    watcher.scan_recent()
    assert picture in watcher.pending
    watcher.drain(time.monotonic() + 1)
    received = service.store.camera_health()["yard"]["received_at"]
    with TestClient(create_app(settings, service)) as client:
        camera = client.get("/api/cameras").json()[0]
        assert camera["status"] == "stale"
        assert camera["last_received_at_source"] == "file_mtime"
        assert camera["last_analyzed_at"]
    watcher.scan_recent()
    assert service.store.camera_health()["yard"]["received_at"] == received


def test_cross_camera_comparison_uses_immutable_profiles_and_snapshot_cache(
    settings, service, images, detector
):
    for folder, category in (("people", ["people"]), ("vehicles", ["vehicles"])):
        (settings.workspace / folder).mkdir()
        service.store.set_camera_profile(folder, {"source_folder": folder, "categories": category})
    before = settings.workspace / "people" / "before.jpg"
    after = settings.workspace / "vehicles" / "after.jpg"
    before.write_bytes(images[0].read_bytes())
    after.write_bytes(images[1].read_bytes())
    service.settings.inference_size = 1536
    assert service.profile_options(before)["inference_size"] == 1536
    reference = service.wait(service.submit("image", before)["id"])
    calls = detector.calls
    result = service.wait(service.submit("compare", after, before)["id"])["result"]
    assert result["detections"] == []
    assert detector.calls == calls + 1
    assert result["comparison"]["changes"][0]["kind"] == "disappeared"
    assert reference["result"]["detections"]


def test_source_change_cancels_old_queue_before_switch(settings, service, images, tmp_path):
    old_job = None
    new_source = tmp_path / "new-source"
    new_source.mkdir()
    gate = threading.Event()
    blocker = service.executor.submit(gate.wait)
    try:
        with TestClient(create_app(settings, service)) as client:
            old_job = service.submit("image", images[0])
            # A queued cancellation doesn't need to wait for the unrelated executor blocker.
            response = client.patch("/api/config", json={"workspace": str(new_source)})
            assert response.status_code == 200
            assert service.store.get(old_job["id"])["status"] == "cancelled"
            assert settings.workspace == new_source
            assert images[0].exists()
            gate.set()
    finally:
        gate.set()
    blocker.result(timeout=5)


def test_source_change_does_not_inherit_source_deletion(settings, service, tmp_path):
    new_source = tmp_path / "new-camera"
    new_source.mkdir()
    original = new_source / "old-original.jpg"
    original.write_bytes(b"never silently delete")
    old = (datetime.now(UTC) - timedelta(days=5)).timestamp()
    os.utime(original, (old, old))
    settings.source_retention_enabled = True
    with TestClient(create_app(settings, service)) as client:
        response = client.patch(
            "/api/config",
            json={
                "workspace": str(new_source),
                "watch_enabled": False,
            },
        )
        assert response.status_code == 200
        assert response.json()["source_retention_enabled"] is False
        assert client.app.state.cleanup is None
        assert original.exists()


def test_adding_camera_mapping_reindexes_cached_generic_image(service, images, detector):
    unidentified = service.wait(service.submit("image", images[0])["id"])
    calls = detector.calls
    service.store.set_camera_profile("yard", {"source_folder": "", "timezone": "UTC"})
    identified = service.wait(service.submit("image", images[0])["id"])
    assert identified["id"] != unidentified["id"]
    assert service.store.camera_history("yard").items[0].id == identified["id"]
    assert service.store.camera_detections()[0].camera_id == "yard"
    assert detector.calls == calls
    service.store.set_camera_profile("yard", {"timezone": "Europe/Bucharest"})
    adjusted = service.wait(service.submit("image", images[0])["id"])
    assert adjusted["id"] != identified["id"]
    assert detector.calls == calls


def test_api_root_mapping_normalizes_and_rejects_nested_overlap(settings, service, images):
    nested = settings.workspace / "yard"
    nested.mkdir()
    with TestClient(create_app(settings, service)) as client:
        response = client.patch("/api/cameras/root", json={"source_folder": ""})
        assert response.status_code == 200
        assert response.json()["source_folder"] == ""
        job = service.wait(service.submit("image", images[0])["id"])
        assert service.store.camera_history("root").items[0].id == job["id"]
        assert client.patch("/api/cameras/yard", json={"source_folder": "yard"}).status_code == 400
        assert client.patch("/api/cameras/root", json={"source_folder": None}).status_code == 200
        assert service.source_camera(images[0]) is None


def test_tiled_inference_cancels_between_predictions(service, detector):
    import numpy as np

    from reowork.tracker import JobCancelledError

    cancel = threading.Event()

    def detect(frame):
        cancel.set()
        return []

    detector.detect = detect
    with pytest.raises(JobCancelledError, match="Cancelled by user"):
        service._detect_frame(
            np.zeros((500, 500, 3), dtype=np.uint8),
            {"tile_size": 320, "confidence": 0.5},
            cancel,
        )


def test_deferred_backlog_survives_watcher_restart(settings, service, images):
    settings.watcher_max_pending = 1
    first = DirectoryWatcher(settings, service)
    first.notice(images[0])
    first.notice(images[1])
    restarted = DirectoryWatcher(settings, service)
    restarted.promote_deferred()
    restarted.drain(time.monotonic() + 1)
    restarted.drain(time.monotonic() + 2)
    assert len(service.store.recent()) == 2
    assert service.store.deferred_count(settings.workspace) == 0


def test_library_never_exposes_unsupported_or_hidden_files(settings, service, images):
    for name in ("README.txt", "config.yaml", ".secret.jpg"):
        (settings.workspace / name).write_text("not a media sample")
    with TestClient(create_app(settings, service)) as client:
        rows = client.get("/api/tree").json()["entries"]
        assert {row["name"] for row in rows} == {image.name for image in images}


def test_unavailable_configured_source_keeps_health_endpoint_usable(settings, service):
    settings.setup_complete = True
    settings.watch_enabled = True
    settings.workspace.rmdir()
    with TestClient(create_app(settings, service)) as client:
        health = client.get("/api/health").json()
        assert health["source"]["accessible"] is False
        assert health["source"]["error"]
        assert client.app.state.watcher is None
        assert not settings.workspace.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction containment regression")
def test_windows_directory_junction_cannot_escape_source(settings, service, tmp_path):
    junction = settings.workspace / "outside"
    junction.symlink_to(tmp_path, target_is_directory=True)
    with TestClient(create_app(settings, service)) as client:
        assert client.get("/api/tree", params={"path": "outside"}).status_code == 400
        assert (
            client.patch("/api/cameras/yard", json={"source_folder": "outside"}).status_code == 400
        )
