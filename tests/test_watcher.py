import os
import time
from datetime import datetime, timedelta

import pytest

from reowork.pipeline import AnalysisService
from reowork.watcher import DirectoryWatcher


def snapshot(settings, image, index, camera="00", folder=""):
    timestamp = (datetime(2026, 10, 31, 12) + timedelta(seconds=index * 30)).strftime(
        "%Y%m%d%H%M%S"
    )
    path = settings.workspace / folder / f"NVR_{camera}_{timestamp}.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(image.read_bytes())
    return path


def test_startup_selects_five_newest_pictures_per_camera_and_folder(
    settings, service, detector, images, clip
):
    root = [snapshot(settings, images[index % 2], index) for index in range(7)]
    for index, path in enumerate(root):
        modified = time.time() + 7 - index
        os.utime(path, (modified, modified))
    other_camera = [snapshot(settings, images[index], index, camera="01") for index in range(2)]
    other_folder = [
        snapshot(settings, images[index], index, folder="recorder-b") for index in range(2)
    ]
    snapshot(settings, images[0], 9, folder="gmail/account")
    snapshot(settings, images[0], 9, folder="GMAIL/account")
    video = settings.workspace / "NVR_00_20261031121000.avi"
    video.write_bytes(clip.read_bytes())
    watcher = DirectoryWatcher(settings, service)
    watcher.scan_recent()
    assert set(watcher.pending) == set(root[2:] + other_camera + other_folder)
    watcher.drain(min(item.since for item in watcher.pending.values()))
    assert service.store.recent() == []
    watcher.drain(
        max(item.since for item in watcher.pending.values()) + settings.stable_seconds + 1
    )
    jobs = {job["source"]: job for job in service.store.recent()}
    assert len(jobs) == 9
    assert all(job["status"] == "completed" for job in jobs.values())
    assert root[0].name not in jobs and root[1].name not in jobs
    first = jobs[root[2].name]["result"]["investigation"]
    assert [frame["source"] for frame in first["snapshots"]] == [path.name for path in root[:3]]
    assert detector.calls == 11


def test_live_startup_catches_up_after_downtime_and_reuses_completed_jobs(
    settings, service, detector, images
):
    paths = [snapshot(settings, images[index], index) for index in range(2)]
    initial = DirectoryWatcher(settings, service)
    initial.scan_recent()
    initial.drain(time.monotonic() + 1)
    original = {job["source"]: job["id"] for job in service.store.recent()}
    assert detector.calls == 2
    service.close()
    paths.extend(snapshot(settings, images[index % 2], index) for index in range(2, 5))
    restarted = AnalysisService(settings, detector)
    try:
        for _ in range(2):
            watcher = DirectoryWatcher(settings, restarted)
            watcher.start()
            try:
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    jobs = restarted.store.recent()
                    with watcher.lock:
                        pending = bool(watcher.pending)
                    if (
                        len(jobs) == 5
                        and not pending
                        and all(job["status"] == "completed" for job in jobs)
                    ):
                        break
                    time.sleep(0.05)
                assert len(jobs) == 5
                assert not pending
                assert all(job["status"] == "completed" for job in jobs)
                identities = {job["source"]: job["id"] for job in jobs}
                assert all(identities[source] == identity for source, identity in original.items())
                assert set(identities) == {path.name for path in paths}
                assert detector.calls == 5
            finally:
                watcher.stop()
    finally:
        restarted.close()


def test_startup_waits_for_incomplete_upload_to_become_stable(settings, service, images):
    path = settings.workspace / "NVR_00_20261031120000.jpg"
    path.write_bytes(b"")
    watcher = DirectoryWatcher(settings, service)
    watcher.scan_recent()
    watcher.drain(time.monotonic() + 1)
    assert service.store.recent() == []
    path.write_bytes(images[0].read_bytes())
    watcher.drain(time.monotonic() + 1)
    assert service.store.recent() == []
    watcher.drain(time.monotonic() + 1)
    assert service.store.recent()[0]["status"] == "completed"


def test_startup_skips_expired_pictures_reference_invalid_captures_and_aliases(
    settings, service, images, caplog
):
    settings.retention_enabled = True
    settings.source_retention_enabled = True
    expired = snapshot(settings, images[0], 9)
    modified = time.time() - 49 * 3600
    os.utime(expired, (modified, modified))
    recent = snapshot(settings, images[0], 0)
    reference = snapshot(settings, images[0], 1, camera="01")
    settings.reference_image = reference
    invalid = settings.workspace / "NVR_00_20260230000000.jpg"
    invalid.write_bytes(images[0].read_bytes())
    alias = settings.workspace / recent.name.replace("NVR_00_", "NVR_99_")
    alias.symlink_to(recent)
    watcher = DirectoryWatcher(settings, service)
    watcher.scan_recent()
    assert set(watcher.pending) == {recent}
    assert "invalid NVR capture timestamp" in caplog.text
    assert "startup camera-image alias" in caplog.text


def test_startup_preserves_fixed_reference_mode(settings, service, images):
    paths = [snapshot(settings, images[index % 2], index) for index in range(3)]
    settings.reference_mode = "fixed"
    settings.reference_image = paths[0]
    watcher = DirectoryWatcher(settings, service)
    watcher.scan_recent()
    watcher.drain(time.monotonic() + 1)
    jobs = service.store.recent()
    assert len(jobs) == 2
    assert all(job["kind"] == "compare" and job["reference"] == paths[0].name for job in jobs)
    assert all(job["result"]["investigation"] is None for job in jobs)


def test_failed_startup_scan_stops_observer_before_propagating_error(
    settings, service, monkeypatch
):
    watcher = DirectoryWatcher(settings, service)

    def fail():
        raise OSError("Could not read startup pictures")

    monkeypatch.setattr(watcher, "scan_recent", fail)
    with pytest.raises(OSError, match="Could not read startup pictures"):
        watcher.start()
    assert not watcher.observer.is_alive()
    assert not watcher.thread.is_alive()


def test_stable_uploads_and_previous_reference(settings, service, images):
    watcher = DirectoryWatcher(settings, service)
    watcher.notice(images[0])
    watcher.drain()
    assert service.store.recent() == []
    watcher.drain(time.monotonic() + 1)
    assert len(service.store.recent()) == 1
    watcher.notice(images[1])
    watcher.drain(time.monotonic() + 1)
    jobs = service.store.recent()
    assert len(jobs) == 2
    compared = next(job for job in jobs if job["kind"] == "compare")
    assert compared["reference"] == images[0].name
    watcher.drain(time.monotonic() + 2)
    assert len(service.store.recent()) == 2


def test_nvr_images_in_shared_folder_use_separate_camera_and_generic_baselines(
    settings, service, images
):
    watcher = DirectoryWatcher(settings, service)
    names = [
        "NVR_00_20261025202232.jpg",
        "NVR_01_20261025202233.jpg",
        "unidentified.jpg",
        "NVR_00_20261025202234.jpg",
        "NVR_01_20261025202235.JPG",
    ]
    for name in names:
        path = settings.workspace / name
        path.write_bytes(images[0].read_bytes())
        watcher.notice(path)
        watcher.drain(time.monotonic() + 1)
    jobs = {job["source"]: job for job in service.store.recent()}
    for name in names[:3]:
        assert jobs[name]["kind"] == "image"
        assert jobs[name]["reference"] is None
    assert jobs[names[3]]["reference"] == names[0]
    assert jobs[names[4]]["reference"] == names[1]
    assert all(job["status"] == "completed" for job in jobs.values())


def test_nvr_pending_images_use_capture_timestamp_instead_of_upload_mtime(
    settings, service, images
):
    watcher = DirectoryWatcher(settings, service)
    names = [f"NVR_00_202610252022{second}.jpg" for second in ("32", "33", "34")]
    for index, name in enumerate(names):
        path = settings.workspace / name
        path.write_bytes(images[0].read_bytes())
        stamp = (10 - index) * 1_000_000_000
        os.utime(path, ns=(stamp, stamp))
        watcher.notice(path)
    watcher.drain(time.monotonic() + 1)
    jobs = {job["source"]: job for job in service.store.recent()}
    assert jobs[names[0]]["kind"] == "image"
    assert jobs[names[1]]["reference"] == names[0]
    assert jobs[names[2]]["reference"] == names[1]


def test_late_nvr_capture_does_not_compare_backwards_or_replace_newer_baseline(
    settings, service, images
):
    watcher = DirectoryWatcher(settings, service)
    names = [f"NVR_00_202610252022{second}.jpg" for second in ("33", "32", "34")]
    for name in names:
        path = settings.workspace / name
        path.write_bytes(images[0].read_bytes())
        watcher.notice(path)
        watcher.drain(time.monotonic() + 1)
    jobs = {job["source"]: job for job in service.store.recent()}
    assert jobs[names[1]]["kind"] == "image"
    assert jobs[names[1]]["reference"] is None
    assert jobs[names[2]]["reference"] == names[0]


def test_identical_nvr_camera_ids_in_different_folders_remain_separate(settings, service, images):
    watcher = DirectoryWatcher(settings, service)
    for second in ("32", "33"):
        for directory in ("recorder-a", "recorder-b"):
            path = settings.workspace / directory / f"NVR_00_202610252022{second}.jpg"
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(images[0].read_bytes())
            watcher.notice(path)
    watcher.drain(time.monotonic() + 1)
    jobs = {job["source"]: job for job in service.store.recent()}
    for directory in ("recorder-a", "recorder-b"):
        assert jobs[f"{directory}/NVR_00_20261025202232.jpg"]["kind"] == "image"
        assert jobs[f"{directory}/NVR_00_20261025202233.jpg"]["reference"] == (
            f"{directory}/NVR_00_20261025202232.jpg"
        )


def test_changed_upload_resets_stability(settings, service, images):
    watcher = DirectoryWatcher(settings, service)
    path = images[0]
    watcher.notice(path)
    path.write_bytes(path.read_bytes() + b"more")
    watcher.drain(time.monotonic() + 1)
    assert service.store.recent() == []
    watcher.drain()
    assert service.store.recent() == []
    watcher.drain(time.monotonic() + 1)
    assert len(service.store.recent()) == 1


def test_fixed_reference_not_processed_as_upload(settings, service, images):
    settings.reference_mode = "fixed"
    settings.reference_image = images[0]
    watcher = DirectoryWatcher(settings, service)
    watcher.notice(images[0])
    watcher.notice(images[1])
    watcher.drain(time.monotonic() + 1)
    jobs = service.store.recent()
    assert len(jobs) == 1
    assert jobs[0]["kind"] == "compare"


def test_live_observer_recurses_and_handles_renamed_upload(settings, service, images):
    watcher = DirectoryWatcher(settings, service)
    watcher.start()
    try:
        folder = settings.workspace / "camera"
        folder.mkdir()
        pending = folder / "upload.tmp"
        pending.write_bytes(images[0].read_bytes())
        pending.rename(folder / "new.jpg")
        deadline = time.monotonic() + 8
        jobs = []
        while time.monotonic() < deadline:
            jobs = service.store.recent()
            if jobs and jobs[0]["status"] == "completed":
                break
            time.sleep(0.1)
        assert len(jobs) == 1
        assert jobs[0]["source"] == "camera/new.jpg"
        assert jobs[0]["status"] == "completed"
    finally:
        watcher.stop()


@pytest.mark.parametrize("already_pending", [False, True])
def test_disabled_video_uploads_are_skipped_while_images_still_process(
    settings, service, images, clip, already_pending
):
    watcher = DirectoryWatcher(settings, service)
    if already_pending:
        watcher.notice(clip)
    service.set_video_analysis_enabled(False)
    watcher.notice(clip)
    watcher.notice(images[0])
    watcher.drain(time.monotonic() + 1)
    jobs = service.store.recent()
    assert len(jobs) == 1
    assert jobs[0]["kind"] == "image"
    assert jobs[0]["status"] == "completed"
    assert clip.is_file()
    assert watcher.pending == {}
