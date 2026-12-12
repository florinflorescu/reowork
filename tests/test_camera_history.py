import base64
import json
from datetime import datetime, timedelta

import cv2
import numpy as np
from fastapi.testclient import TestClient

from reowork.api.app import create_app
from reowork.models import Analysis, Investigation, Snapshot, SnapshotVideo
from reowork.store import Store


def source(index, camera="00", folder="yard", extension="jpg"):
    captured = datetime(2026, 11, 1, 6) + timedelta(seconds=index * 30)
    return f"{folder}/NVR_{camera}_{captured:%Y%m%d%H%M%S}.{extension}"


def record(store, identity, path, kind="image", status="completed", video=False):
    store.create(identity, identity, kind, path, None)
    if status == "failed":
        store.fail(identity, "Could not decode the picture")
    elif status == "running":
        store.progress(identity, 0.42, "Analyzing snapshots")
    elif status == "completed":
        timestamp = path.rsplit("_", 1)[-1].split(".")[0]
        window = None
        if video and kind != "video":
            window = Investigation(
                window_start=timestamp,
                captured_at=timestamp,
                snapshots=[Snapshot(source=path, captured_at=timestamp, detections=[])],
                video=SnapshotVideo(
                    artifact="window-video",
                    hold_seconds=1,
                    duration_seconds=1,
                    width=300,
                    height=200,
                    size_bytes=1024,
                ),
            )
        store.finish(Analysis(id=identity, kind=kind, source=path, investigation=window))


def test_camera_history_includes_static_failed_and_active_analyses_and_video_metadata(
    settings, service
):
    store = service.store
    record(store, "completed", source(0), video=True)
    record(store, "failed", source(1, folder="driveway"), kind="compare", status="failed")
    record(store, "queued", source(2), status="queued")
    record(store, "running", source(3, extension="mp4"), kind="video", status="running")
    record(store, "other", source(99, camera="01"))
    record(store, "gmail", source(99, folder="gmail/account"))
    record(store, "uppercase-gmail", source(99, folder="GMAIL/account"))
    record(store, "generic", "snapshot.jpg")
    with TestClient(create_app(settings, service)) as client:
        response = client.get("/api/cameras/00/analyses")
        assert response.status_code == 200
        page = response.json()
        assert [item["id"] for item in page["items"]] == [
            "running",
            "queued",
            "failed",
            "completed",
        ]
        assert [item["status"] for item in page["items"]] == [
            "running",
            "queued",
            "failed",
            "completed",
        ]
        completed = page["items"][-1]
        assert completed["has_video"] is True
        assert completed["snapshots"] == 1
        assert "result" not in completed
        assert page["items"][0]["has_video"] is False
        assert page["items"][1]["snapshots"] == 0
        assert page["items"][2]["folder"] == "driveway"
        assert page["items"][2]["error"] == "Could not decode the picture"
        assert page["next_cursor"] is None


def test_camera_history_paginates_beyond_recent_fifty_without_duplicates_or_new_arrival_shifts(
    settings, service
):
    store = service.store
    for index in range(62):
        record(store, f"job-{index}", source(index))
        created = datetime(2026, 11, 1, 7) - timedelta(seconds=index)
        with store.connection() as db:
            db.execute(
                "UPDATE jobs SET created_at=? WHERE id=?",
                (created.isoformat() + "Z", f"job-{index}"),
            )
    record(store, "other-camera", source(99, camera="01"))
    record(store, "similar-id", source(99, camera="000"))
    with TestClient(create_app(settings, service)) as client:
        page = client.get("/api/cameras/00/analyses").json()
        identities = [item["id"] for item in page["items"]]
        assert len(identities) == 20 and identities[0] == "job-61"
        record(store, "new-arrival", source(62))
        while page["next_cursor"] is not None:
            page = client.get(
                "/api/cameras/00/analyses",
                params={
                    "cursor": page["next_cursor"],
                },
            ).json()
            identities.extend(item["id"] for item in page["items"])
        assert identities == [f"job-{index}" for index in range(61, -1, -1)]
        assert len(set(identities)) == 62
        assert client.get("/api/cameras/00/analyses").json()["items"][0]["id"] == "new-arrival"


def test_camera_history_cursor_preserves_timestamp_ties(settings, service):
    store = service.store
    for identity in ("a", "b"):
        record(store, identity, source(1))
    with store.connection() as db:
        db.execute("UPDATE jobs SET created_at='2026-11-01T06:00:00.000Z'")
    with TestClient(create_app(settings, service)) as client:
        first = client.get("/api/cameras/00/analyses", params={"limit": 1}).json()
        assert first["items"][0]["id"] == "b"
        second = client.get(
            "/api/cameras/00/analyses",
            params={
                "limit": 1,
                "cursor": first["next_cursor"],
            },
        ).json()
        assert second["items"][0]["id"] == "a"
        assert second["next_cursor"] is None


def test_camera_history_validates_camera_and_paging_inputs(settings, service):
    record(service.store, "known", source(0))
    with TestClient(create_app(settings, service)) as client:
        assert client.get("/api/cameras/99/analyses").status_code == 404
        assert client.get("/api/cameras/a%5Cb/analyses").status_code == 400
        for limit in (0, 101):
            assert (
                client.get("/api/cameras/00/analyses", params={"limit": limit}).status_code == 422
            )
        cursors = ["!", base64.urlsafe_b64encode(b"not JSON").decode()]
        cursors.extend(
            base64.urlsafe_b64encode(json.dumps(value).encode()).decode()
            for value in ([], {}, ["one", "two"], ["", "two", "three"], [1, 2, 3])
        )
        for cursor in cursors:
            assert (
                client.get("/api/cameras/00/analyses", params={"cursor": cursor}).status_code == 400
            )
        assert (
            client.get(
                "/api/cameras/00/analyses",
                params={"cursor": "x" * 513},
            ).status_code
            == 422
        )


def test_camera_history_backfills_existing_jobs_and_removes_retired_entries(settings, service):
    store = service.store
    record(store, "existing", source(1))
    original = store.get("existing")
    with store.connection() as db:
        db.execute("DROP TABLE camera_analyses")
    reopened = Store(settings.output)
    assert reopened.camera_history("00").items[0].id == "existing"
    assert reopened.get("existing") == original
    reopened.delete_job("existing")
    assert reopened.camera_history("00").items == []
    assert reopened.has_camera("00")
    with reopened.connection() as db:
        assert db.execute("SELECT count(*) FROM camera_analyses").fetchone()[0] == 0


def test_video_only_and_mask_only_cameras_can_open_history(settings, service):
    record(service.store, "video", source(0, camera="01", extension="mp4"), kind="video")
    pixels = np.zeros((10, 10), dtype=np.uint8)
    pixels[:, :5] = 255
    _, encoded = cv2.imencode(".png", pixels)
    service.masks.save("02", encoded.tobytes())
    with TestClient(create_app(settings, service)) as client:
        cameras = client.get("/api/cameras").json()
        assert {camera["camera_id"] for camera in cameras} == {"01", "02"}
        assert all(camera["source"] is None for camera in cameras)
        assert client.patch("/api/cameras/01", json={"name": "Video camera"}).status_code == 200
        page = client.get("/api/cameras/01/analyses").json()
        assert page["items"][0]["kind"] == "video"
        assert page["items"][0]["has_video"] is True
        assert client.get("/api/cameras/02/analyses").json() == {"items": [], "next_cursor": None}
