import time

from fastapi.testclient import TestClient

from reowork.api.app import create_app
from reowork.models import Analysis, Change, Comparison, Detection
from reowork.store import Store
from reowork.watcher import DirectoryWatcher


def snapshot(camera, second, folder="yard"):
    return f"{folder}/NVR_{camera}_202610290800{second:02d}.jpg"


def record(store, identity, source, reference, changes):
    objects = [
        Detection(label=label, confidence=0.9, bbox=(10, 10, 40, 40)) for _, label in changes
    ]
    comparison = None
    if reference:
        comparison = Comparison(
            changes=[
                Change(
                    kind=kind,
                    label=label,
                    before=None if kind == "appeared" else detection,
                    after=None if kind == "disappeared" else detection,
                    displacement=(20, 0) if kind == "moved" else None,
                )
                for (kind, label), detection in zip(changes, objects, strict=True)
            ],
            motion_regions=[],
            reference_size=(100, 100),
            current_size=(100, 100),
        )
    kind = "compare" if reference else "image"
    store.create(identity, identity, kind, source, reference)
    store.finish(
        Analysis(
            id=identity,
            kind=kind,
            source=source,
            reference=reference,
            detections=objects,
            comparison=comparison,
        )
    )


def test_activity_filters_before_selecting_latest_event_per_camera(service):
    store = service.store
    record(store, "person", snapshot("00", 20), snapshot("00", 10), [("appeared", "person")])
    record(store, "car", snapshot("00", 30), snapshot("00", 20), [("moved", "car")])
    record(store, "static", snapshot("00", 40), snapshot("00", 30), [("unchanged", "person")])
    record(store, "animal", snapshot("01", 25), snapshot("01", 10), [("disappeared", "dog")])
    assert [event.job_id for event in store.camera_activity()] == ["car", "animal"]
    assert [event.job_id for event in store.camera_activity("people")] == ["person"]
    assert [event.job_id for event in store.camera_activity("vehicles")] == ["car"]
    animals = store.camera_activity("animals")
    assert animals[0].job_id == "animal"
    assert animals[0].changes[0].kind == "disappeared"


def test_activity_aggregates_counts_without_merging_identical_ids_in_other_folders(service):
    store = service.store
    changes = [("moved", "person"), ("moved", "person"), ("appeared", "cat")]
    record(store, "a", snapshot("00", 20, "a"), snapshot("00", 10, "a"), changes)
    record(store, "b", snapshot("00", 30, "b"), snapshot("00", 10, "b"), [("moved", "car")])
    events = store.camera_activity()
    assert [(event.folder, event.camera_id) for event in events] == [("b", "00"), ("a", "00")]
    assert {(change.kind, change.label): change.count for change in events[1].changes} == {
        ("moved", "person"): 2,
        ("appeared", "cat"): 1,
    }


def test_activity_excludes_gmail_unconfirmed_and_invalid_comparisons(service):
    store = service.store
    change = [("appeared", "person")]
    record(store, "baseline", snapshot("00", 10), None, change)
    record(
        store,
        "gmail",
        snapshot("00", 20, "gmail/account"),
        snapshot("00", 10, "gmail/account"),
        change,
    )
    record(store, "cross-camera", snapshot("00", 20), snapshot("01", 10), change)
    record(store, "cross-folder", snapshot("00", 20, "a"), snapshot("00", 10, "b"), change)
    record(store, "reverse-time", snapshot("00", 10), snapshot("00", 20), change)
    record(store, "unknown", "yard/photo.jpg", "yard/before.jpg", change)
    assert store.camera_activity() == []


def test_activity_uses_capture_time_not_processing_order_and_survives_restart(service):
    store = service.store
    record(store, "new-capture", snapshot("00", 30), snapshot("00", 20), [("moved", "person")])
    record(store, "late-upload", snapshot("00", 20), snapshot("00", 10), [("moved", "person")])
    restored = Store(store.output)
    assert [event.job_id for event in restored.camera_activity()] == ["new-capture"]


def test_activity_searches_beyond_recent_history_limit(service):
    store = service.store
    record(store, "quiet-camera", snapshot("01", 20), snapshot("01", 10), [("moved", "cat")])
    for index in range(55):
        record(store, f"static-{index}", snapshot("00", index), None, [("unchanged", "person")])
    assert "quiet-camera" not in {job["id"] for job in store.recent()}
    assert [event.job_id for event in store.camera_activity("animals")] == ["quiet-camera"]


def test_ftp_scene_change_is_available_through_activity_api(settings, service, images):
    watcher = DirectoryWatcher(settings, service)
    for second, image in zip((10, 20), images, strict=True):
        path = settings.workspace / f"NVR_00_202610290800{second}.jpg"
        path.write_bytes(image.read_bytes())
        watcher.notice(path)
        watcher.drain(time.monotonic() + 1)
    with TestClient(create_app(settings, service)) as client:
        response = client.get("/api/activity", params={"category": "people"})
        assert response.status_code == 200
        event = response.json()[0]
        assert event["camera_id"] == "00"
        assert event["captured_at"] == "20261029080020"
        assert event["changes"] == [{"kind": "moved", "label": "person", "count": 1}]
        assert client.get(f"/api/jobs/{event['job_id']}").json()["status"] == "completed"
        assert client.get(f"/api/jobs/{event['job_id']}/artifacts/annotated").status_code == 200
        assert client.get("/api/activity", params={"category": "unknown"}).status_code == 422


def test_latest_detections_include_single_and_static_pictures_with_category_filtering(
    settings, service
):
    store = service.store
    record(store, "old-change", snapshot("02", 10), snapshot("02", 0), [("moved", "cat")])
    current = "today/NVR_02_20261101104230.jpg"
    record(
        store,
        "today",
        current,
        None,
        [("unchanged", "person"), ("unchanged", "person"), ("unchanged", "bench")],
    )
    record(store, "static", snapshot("01", 30), snapshot("01", 20), [("unchanged", "car")])
    record(store, "no-objects", "today/NVR_02_20261101104300.jpg", None, [])
    with TestClient(create_app(settings, service)) as client:
        events = client.get("/api/detections").json()
        assert [event["job_id"] for event in events] == ["today", "static"]
        assert events[0]["captured_at"] == "20261101104230"
        assert events[0]["detections"] == [
            {"label": "bench", "count": 1},
            {"label": "person", "count": 2},
        ]
        assert events[0]["artifact"] == "annotated"
        people = client.get("/api/detections?category=people").json()
        assert len(people) == 1
        assert people[0]["detections"] == [{"label": "person", "count": 2}]
        assert client.get("/api/detections?category=animals").json()[0]["job_id"] == "old-change"
        assert client.get("/api/detections?category=vehicles").json()[0]["job_id"] == "static"
        assert client.get("/api/detections?category=unknown").status_code == 422


def test_latest_detections_choose_capture_order_across_folders_and_survive_restart(service):
    store = service.store
    record(store, "latest", snapshot("00", 30, "a"), None, [("unchanged", "person")])
    record(store, "processed-later", snapshot("00", 20, "b"), None, [("unchanged", "car")])
    record(store, "gmail", snapshot("00", 50, "gmail/account"), None, [("unchanged", "person")])
    record(store, "generic", "photo.jpg", None, [("unchanged", "person")])
    store.create("failed", "failed", "image", snapshot("00", 59), None)
    store.fail("failed", "Corrupt picture")
    store.create("video", "video", "video", snapshot("00", 58).replace(".jpg", ".mp4"), None)
    store.finish(
        Analysis(
            id="video",
            kind="video",
            source=snapshot("00", 58).replace(".jpg", ".mp4"),
            detections=[Detection(label="person", confidence=0.9, bbox=(1, 1, 5, 5))],
        )
    )
    for index in range(55):
        record(store, f"empty-{index}", snapshot("01", index), None, [])
    restored = Store(store.output)
    assert [event.job_id for event in restored.camera_detections()] == ["latest"]
    assert restored.camera_detections()[0].folder == "a"
