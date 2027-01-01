import os
from datetime import UTC, datetime, timedelta

import cv2
from fastapi.testclient import TestClient

from reowork.api.app import create_app
from reowork.config import Settings
from reowork.pipeline import AnalysisService


def test_source_setup_preserves_originals_and_survives_restart(
    settings, service, detector, images, tmp_path
):
    source = tmp_path / "Camera uploads"
    source.mkdir()
    original = source / "original.jpg"
    original.write_bytes(images[0].read_bytes())
    old = (datetime.now(UTC) - timedelta(days=3)).timestamp()
    os.utime(original, (old, old))
    with TestClient(create_app(settings, service)) as client:
        response = client.patch(
            "/api/config",
            json={
                "workspace": str(source),
                "watch_enabled": False,
                "retention_enabled": True,
                "source_retention_enabled": False,
                "retention_days": 1,
                "source_retention_days": 1,
                "setup_complete": True,
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["workspace_path"] == str(source.resolve())
        assert response.json()["setup_complete"] is True
        preview = client.get("/api/retention/preview")
        assert preview.status_code == 200, preview.text
        service.cleanup()
        assert original.is_file()
        health = client.get("/api/health").json()
        assert health["source"]["accessible"] is True
        assert health["source"]["path"] == str(source.resolve())

    restarted_settings = Settings(
        workspace=tmp_path / "old-workspace",
        output=settings.output,
        retention_enabled=False,
    )
    restarted = AnalysisService(restarted_settings, detector)
    with TestClient(create_app(restarted_settings, restarted)) as client:
        restored = client.get("/api/config").json()
        assert restored["workspace_path"] == str(source.resolve())
        assert restored["setup_complete"] is True
        assert restored["source_retention_enabled"] is False
        assert client.get("/api/health").json()["source"]["accessible"] is True
    assert original.is_file()


def test_switching_sources_cannot_inherit_permission_to_delete_originals(
    settings, service, images, tmp_path
):
    new_source = tmp_path / "Unrelated originals"
    new_source.mkdir()
    original = new_source / "old-picture.jpg"
    original.write_bytes(images[0].read_bytes())
    old = (datetime.now(UTC) - timedelta(days=30)).timestamp()
    os.utime(original, (old, old))
    with TestClient(create_app(settings, service)) as client:
        enabled = client.patch(
            "/api/config",
            json={"source_retention_enabled": True, "confirm_source_deletion": True},
        )
        assert enabled.status_code == 200, enabled.text
        connected = client.patch(
            "/api/config", json={"workspace": str(new_source), "watch_enabled": False}
        )
        assert connected.status_code == 200, connected.text
        assert connected.json()["source_retention_enabled"] is False
        service.cleanup()
        assert original.is_file()


def test_mapped_camera_flows_through_library_analysis_history_and_health(settings, service, images):
    folder = settings.workspace / "yard"
    folder.mkdir()
    for index, image in enumerate(images):
        frame = cv2.imread(str(image))
        assert cv2.imwrite(str(folder / f"image-{index}.jpg"), frame)
    with TestClient(create_app(settings, service)) as client:
        unidentified = client.post("/api/analyze/image", json={"path": "yard/image-0.jpg"})
        assert unidentified.status_code == 202, unidentified.text
        service.wait(unidentified.json()["id"])
        response = client.patch(
            "/api/cameras/yard",
            json={
                "name": "Back yard",
                "source_folder": "yard",
                "timezone": "UTC",
                "profile": "balanced",
            },
        )
        assert response.status_code == 200, response.text
        first = client.get(
            "/api/tree", params={"path": "yard", "search": "image", "limit": 1}
        ).json()
        assert len(first["entries"]) == 1
        assert first["next_cursor"]
        second = client.get(
            "/api/tree",
            params={
                "path": "yard",
                "search": "image",
                "limit": 1,
                "cursor": first["next_cursor"],
            },
        ).json()
        assert len(second["entries"]) == 1
        assert second["entries"][0]["path"] != first["entries"][0]["path"]
        submitted = client.post("/api/analyze/image", json={"path": first["entries"][0]["path"]})
        assert submitted.status_code == 202, submitted.text
        assert submitted.json()["id"] != unidentified.json()["id"]
        completed = service.wait(submitted.json()["id"])
        assert completed["status"] == "completed"
        history = client.get(
            "/api/cameras/yard/analyses",
            params={"category": "people", "status": "completed"},
        )
        assert history.status_code == 200, history.text
        assert [item["id"] for item in history.json()["items"]] == [completed["id"]]
        matching = client.get("/api/detections", params={"category": "people"}).json()
        assert any(item["camera_id"] == "yard" for item in matching)
        camera = next(
            item for item in client.get("/api/cameras").json() if item["camera_id"] == "yard"
        )
        assert camera["name"] == "Back yard"
        assert camera["last_analyzed_at"]
        assert camera["last_matching_at"]
        assert client.get("/api/health").json()["source"]["last_analyzed_at"]
