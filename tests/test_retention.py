import logging
import os
import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from reowork.api.app import create_app
from reowork.config import Settings
from reowork.retention import DailyCleanup, clean_old_files
from reowork.store import Store

NOW = datetime(2026, 10, 31, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def opt_into_cleanup(settings):
    settings.retention_enabled = True
    settings.source_retention_enabled = True


def age(path, hours=49):
    timestamp = (NOW - timedelta(hours=hours)).timestamp()
    os.utime(path, (timestamp, timestamp))
    return path


def write(path, hours=49):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"preserved or expired")
    return age(path, hours)


def test_picture_retention_boundaries_and_preserved_paths(settings, service, tmp_path):
    old = write(settings.workspace / "previous-day" / "NVR_00_20261030120000.jpg")
    boundary = write(settings.workspace / "boundary.jpg", 48)
    fresh = write(settings.workspace / "fresh.jpg", 47)
    gmail = write(settings.gmail_directory / "account" / "mail.jpg")
    video = write(settings.workspace / "old.mp4")
    other = write(settings.workspace / "notes.txt")
    reference = write(settings.workspace / "reference.jpg")
    settings.reference_image = reference
    protected = write(settings.workspace / "pending.jpg")
    outside = write(tmp_path / "outside" / "image.jpg")
    alias = settings.workspace / "outside.jpg"
    alias.symlink_to(outside)
    counts = clean_old_files(settings, service.store, {protected}, set(), NOW)
    assert counts["pictures"] == 1
    assert not old.exists()
    assert not old.parent.exists()
    assert settings.workspace.is_dir()
    for path in (boundary, fresh, gmail, video, other, reference, protected, outside, alias):
        assert path.exists()


def test_cleanup_removes_expired_jobs_clips_and_caches_but_keeps_camera_configuration(
    settings, service, images
):
    paths = []
    for second, image in zip((10, 20), images, strict=True):
        path = settings.workspace / "old-day" / f"NVR_00_202610301200{second}.jpg"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(image.read_bytes())
        paths.append(path)
        service.wait(service.submit("image", path)["id"])
    jobs = service.store.recent()
    for job in jobs:
        (settings.output / job["id"] / "window.mp4").write_bytes(b"old clip")
    service.store.set_camera_name("00", "Yard")
    service.set_camera_video_enabled("00", True)
    pixels = np.zeros((10, 10), dtype=np.uint8)
    pixels[:, :5] = 255
    _, encoded = cv2.imencode(".png", pixels)
    mask = service.masks.save("00", encoded.tobytes())
    mask_path = next((settings.output / "masks").iterdir())
    age(mask_path)
    for path in paths:
        age(path)
    for annotation in (settings.output / "snapshots").iterdir():
        age(annotation)
    with service.store.connection() as db:
        db.execute("UPDATE jobs SET created_at='2026-10-28T00:00:00.000Z'")
        db.execute("UPDATE snapshot_detections SET created_at='2026-10-28T00:00:00.000Z'")
    counts = service.cleanup(NOW)
    assert counts["pictures"] == 2
    assert counts["jobs"] == 2
    assert counts["cached_detections"] == 2
    assert service.store.recent() == []
    assert service.store.camera_history("00").items == []
    assert not any((settings.output / job["id"]).exists() for job in jobs)
    assert list((settings.output / "snapshots").iterdir()) == []
    assert service.masks.get("00").digest == mask.digest
    assert service.store.camera_names() == {"00": "Yard"}
    assert service.store.video_cameras() == {"00"}
    assert service.store.cameras()["00"] == paths[-1].relative_to(settings.workspace).as_posix()
    with service.store.connection() as db:
        assert db.execute("SELECT count(*) FROM changes").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM detections").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM camera_analyses").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM camera_detection_summaries").fetchone()[0] == 0
    with TestClient(create_app(settings, service)) as client:
        assert client.get("/api/activity").json() == []
        camera_rows = client.get("/api/cameras").json()
        assert [
            {key: row[key] for key in ("camera_id", "name", "source", "has_mask", "build_video")}
            for row in camera_rows
        ] == [
            {
                "camera_id": "00",
                "name": "Yard",
                "source": None,
                "has_mask": True,
                "build_video": True,
            }
        ]


def test_old_inputs_for_jobs_queued_after_cleanup_are_protected(settings, service, images):
    paths = []
    for second, image in zip((10, 20), images, strict=True):
        path = settings.workspace / f"NVR_00_202610301200{second}.jpg"
        path.write_bytes(image.read_bytes())
        age(path)
        paths.append(path)
    gate = threading.Event()
    blocker = service.executor.submit(gate.wait)
    try:
        cleanup = service.executor.submit(service._cleanup, NOW)
        job = service.submit("image", paths[-1])
    finally:
        gate.set()
    blocker.result(timeout=5)
    assert cleanup.result(timeout=5)["pictures"] == 0
    assert service.wait(job["id"])["status"] == "completed"
    assert all(path.exists() for path in paths)


def test_output_inside_workspace_and_unknown_files_are_not_removed(settings, images):
    nested = Settings(
        workspace=settings.workspace,
        output=settings.workspace / ".outputs",
        retention_enabled=False,
        source_retention_enabled=True,
    )
    store = Store(nested.output)
    kept = write(nested.output / "masks" / "important.jpg")
    unknown = write(nested.output / "unknown.jpg")
    expired = write(nested.workspace / "old.jpg")
    assert clean_old_files(nested, store, set(), set(), NOW)["pictures"] == 1
    assert kept.exists() and unknown.exists() and not expired.exists()


def test_unknown_job_files_and_symlink_destinations_are_preserved(
    settings, service, images, tmp_path
):
    jobs = []
    for image in images:
        jobs.append(service.wait(service.submit("image", image)["id"]))
    unknown = settings.output / jobs[0]["id"] / "keep.txt"
    unknown.write_text("not an application artifact")
    directory = settings.output / jobs[1]["id"]
    for artifact in directory.iterdir():
        artifact.unlink()
    directory.rmdir()
    outside = tmp_path / "external"
    outside.mkdir()
    external_image = outside / "annotated.jpg"
    external_image.write_bytes(b"do not delete")
    directory.symlink_to(outside, target_is_directory=True)
    with service.store.connection() as db:
        db.execute("UPDATE jobs SET created_at='2026-10-28T00:00:00.000Z'")
    counts = clean_old_files(settings, service.store, set(), set(), NOW)
    assert counts["jobs"] == 1
    assert unknown.is_file()
    assert external_image.is_file()
    assert service.store.get(jobs[1]["id"]) is not None


def test_legacy_detection_cache_migration_is_conservative(tmp_path):
    output = tmp_path / "results"
    output.mkdir()
    with sqlite3.connect(output / "results.sqlite3") as db:
        db.execute(
            "CREATE TABLE snapshot_detections "
            "(fingerprint TEXT PRIMARY KEY,detections TEXT NOT NULL)"
        )
        db.execute("INSERT INTO snapshot_detections VALUES ('old','[]')")
    store = Store(output)
    assert store.snapshot_detections("old") == []
    with store.connection() as db:
        assert (
            db.execute(
                "SELECT created_at FROM snapshot_detections WHERE fingerprint='old'"
            ).fetchone()[0]
            is not None
        )


def test_daily_cleanup_runs_once_per_local_day_and_catches_up_after_restart(settings):
    service = SimpleNamespace(store=Store(settings.output), cleanup=Mock(return_value={}))
    scheduler = DailyCleanup(service)
    assert scheduler.run_due(NOW)
    assert not scheduler.run_due(NOW + timedelta(minutes=10))
    assert not DailyCleanup(service).run_due(NOW + timedelta(hours=1))
    assert scheduler.run_due(NOW + timedelta(days=1))
    assert service.cleanup.call_count == 2


def test_daily_cleanup_records_failure_and_retries_without_claiming_success(settings, caplog):
    service = SimpleNamespace(
        store=Store(settings.output), cleanup=Mock(side_effect=PermissionError("file is locked"))
    )
    scheduler = DailyCleanup(service)
    scheduler.stopped.wait = lambda seconds: scheduler.stopped.set()
    with caplog.at_level(logging.ERROR):
        scheduler._loop()
    assert service.store.retention_status()["last_day"] is None
    assert service.store.retention_status()["error"] == "file is locked"
    assert "will retry" in caplog.text
    service.cleanup.side_effect = None
    assert scheduler.run_due(NOW)
    assert service.store.retention_status()["error"] is None


def test_shared_annotations_still_used_by_recent_results_are_preserved(settings, service):
    cache = settings.output / "snapshots"
    cache.mkdir()
    annotation = write(cache / ("a" * 64 + ".jpg"))
    recent = settings.output / ("b" * 32)
    recent.mkdir()
    linked = recent / "lookback-0.jpg"
    linked.hardlink_to(annotation)
    assert clean_old_files(settings, service.store, set(), set(), NOW)["artifacts"] == 0
    assert annotation.is_file() and linked.is_file()


def test_retention_refuses_a_broad_home_directory(settings, service):
    unsafe = settings.model_copy(update={"workspace": Path.home()})
    with pytest.raises(ValueError, match="home directory"):
        clean_old_files(unsafe, service.store, set(), set(), NOW)


def test_server_runs_catchup_cleanup_on_start_and_reports_status(settings, service):
    settings.retention_enabled = True
    old = write(settings.workspace / "old-day" / "snapshot.jpg")
    gmail = write(settings.gmail_directory / "mail.jpg")
    old_stamp = time.time() - 49 * 3600
    for path in (old, gmail):
        os.utime(path, (old_stamp, old_stamp))
    fresh = settings.workspace / "new.jpg"
    fresh.write_bytes(b"new upload")
    with TestClient(create_app(settings, service)) as client:
        deadline = time.monotonic() + 5
        while service.store.retention_status()["last_day"] is None and time.monotonic() < deadline:
            time.sleep(0.01)
        status = client.get("/api/config").json()["retention"]
        assert status["enabled"] is True and status["days"] == 2
        assert status["last_day"] == datetime.now().astimezone().date().isoformat()
        assert status["error"] is None
        assert not old.exists()
        assert fresh.exists() and gmail.exists()
