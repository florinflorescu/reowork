from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from reowork.api.app import create_app
from reowork.config import Settings
from reowork.pipeline import AnalysisService
from reowork.store import Store


@pytest.mark.parametrize("failed_index", [0, 1, 2])
def test_startup_failure_closes_only_started_components(settings, monkeypatch, failed_index):
    settings.watch_enabled = True
    settings.gmail.enabled = True
    settings.retention_enabled = True
    components = [Mock() for _ in range(3)]
    for name, component in zip(
        ("DirectoryWatcher", "GmailIntake", "DailyCleanup"), components, strict=True
    ):
        monkeypatch.setattr(f"reowork.api.app.{name}", Mock(return_value=component))
    components[failed_index].start.side_effect = RuntimeError("startup failed")
    service = Mock()
    with (
        pytest.raises(RuntimeError, match="startup failed"),
        TestClient(create_app(settings, service)),
    ):
        pass
    service.close.assert_called_once_with()
    for index, component in enumerate(components):
        assert component.start.call_count == int(index <= failed_index)
        assert component.stop.call_count == int(index < failed_index)


def test_shutdown_failure_still_closes_other_resources(settings, monkeypatch):
    settings.watch_enabled = True
    settings.gmail.enabled = True
    settings.retention_enabled = True
    components = [Mock() for _ in range(3)]
    for name, component in zip(
        ("DirectoryWatcher", "GmailIntake", "DailyCleanup"), components, strict=True
    ):
        monkeypatch.setattr(f"reowork.api.app.{name}", Mock(return_value=component))
    components[-1].stop.side_effect = RuntimeError("shutdown failed")
    service = Mock()
    with (
        pytest.raises(RuntimeError, match="shutdown failed"),
        TestClient(create_app(settings, service)),
    ):
        pass
    service.close.assert_called_once_with()
    for component in components:
        component.stop.assert_called_once_with()


def test_camera_names_persist_without_changing_camera_identity_or_results(
    settings, service, images
):
    paths = []
    for folder in ("yard", "driveway"):
        directory = settings.workspace / folder
        directory.mkdir()
        path = directory / "NVR_00_20261031080000.jpg"
        path.write_bytes(images[0].read_bytes())
        paths.append(path)
        service.wait(service.submit("image", path)["id"])
    original_jobs = service.store.recent()
    with TestClient(create_app(settings, service)) as client:
        response = client.patch("/api/cameras/00", json={"name": "  Front yard  "})
        assert response.status_code == 200
        assert {key: response.json()[key] for key in ("camera_id", "name", "build_video")} == {
            "camera_id": "00",
            "name": "Front yard",
            "build_video": False,
        }
        cameras = client.get("/api/cameras").json()
        assert len(cameras) == 1
        assert cameras[0]["camera_id"] == "00"
        assert cameras[0]["name"] == "Front yard"
        assert service.store.recent() == original_jobs
        assert Store(settings.output).camera_names() == {"00": "Front yard"}
        assert all(path.is_file() for path in paths)
        assert client.patch("/api/cameras/00", json={"name": "   "}).json()["name"] is None
        assert client.get("/api/cameras").json()[0]["name"] is None
        assert Store(settings.output).camera_names() == {}


def test_camera_rename_validates_input_and_rejects_foreign_origins(settings, service, images):
    path = settings.workspace / "NVR_00_20261031080000.jpg"
    path.write_bytes(images[0].read_bytes())
    service.wait(service.submit("image", path)["id"])
    with TestClient(create_app(settings, service)) as client:
        for body in (
            {"name": "x" * 81},
            {"name": 123},
            {"name": "bad\nname"},
            {"name": "Yard", "camera_id": "01"},
            {},
        ):
            assert client.patch("/api/cameras/00", json=body).status_code == 422
        assert client.patch("/api/cameras/01", json={"name": "Unknown"}).status_code == 404
        assert client.patch("/api/cameras/a%5Cb", json={"name": "Invalid"}).status_code == 400
        assert (
            client.patch(
                "/api/cameras/00",
                json={"name": "Yard"},
                headers={"Origin": "http://evil.example"},
            ).status_code
            == 403
        )
        assert service.store.camera_names() == {}
        assert client.patch("/api/cameras/00", json={"name": "Driver's yard"}).status_code == 200
        assert client.patch("/api/cameras/00", json={"name": None}).status_code == 200
        assert service.store.camera_names() == {}


def test_camera_video_setting_is_persisted_and_independent_of_names(
    settings, service, images, monkeypatch
):
    path = settings.workspace / "NVR_00_20261031080000.jpg"
    path.write_bytes(images[0].read_bytes())
    service.wait(service.submit("image", path)["id"])
    monkeypatch.setattr("reowork.api.app.check_ffmpeg", lambda: "ffmpeg")
    with TestClient(create_app(settings, service)) as client:
        client.patch("/api/cameras/00", json={"name": "Yard"})
        assert client.get("/api/cameras").json()[0]["build_video"] is False
        response = client.patch("/api/cameras/00", json={"build_video": True})
        assert response.status_code == 200
        assert {key: response.json()[key] for key in ("camera_id", "name", "build_video")} == {
            "camera_id": "00",
            "name": "Yard",
            "build_video": True,
        }
        assert Store(settings.output).video_cameras() == {"00"}
        assert client.get("/api/cameras").json()[0]["build_video"] is True
        client.patch("/api/cameras/00", json={"name": None})
        assert service.store.video_cameras() == {"00"}
        for value in (None, "true", 1):
            assert client.patch("/api/cameras/00", json={"build_video": value}).status_code == 422
        assert (
            client.patch(
                "/api/cameras/00",
                json={"build_video": False},
                headers={"Origin": "http://evil.example"},
            ).status_code
            == 403
        )
        assert client.patch("/api/cameras/00", json={"build_video": False}).status_code == 200
        assert Store(settings.output).video_cameras() == set()


def test_camera_video_encoder_check_failure_is_reported_without_enabling(
    settings, service, images, monkeypatch
):
    path = settings.workspace / "NVR_00_20261031080000.jpg"
    path.write_bytes(images[0].read_bytes())
    service.wait(service.submit("image", path)["id"])

    def fail():
        raise RuntimeError("FFmpeg requires libx264")

    monkeypatch.setattr("reowork.api.app.check_ffmpeg", fail)
    with TestClient(create_app(settings, service)) as client:
        response = client.patch("/api/cameras/00", json={"name": "Yard", "build_video": True})
        assert response.status_code == 400
        assert response.json()["detail"] == "FFmpeg requires libx264"
        assert service.store.video_cameras() == set()
        assert service.store.camera_names() == {}


def test_browse_analyze_compare_and_result_artifacts(settings, service, images):
    folder = settings.workspace / "camera"
    folder.mkdir()
    (folder / "nested.jpg").write_bytes(images[0].read_bytes())
    with TestClient(create_app(settings, service)) as client:
        tree = client.get("/api/tree").json()
        assert tree["entries"][0]["name"] == "camera"
        assert (
            client.get("/api/tree", params={"path": "camera"}).json()["entries"][0]["kind"]
            == "image"
        )
        response = client.post("/api/analyze/image", json={"path": images[0].name})
        assert response.status_code == 202
        job = service.wait(response.json()["id"])
        assert client.get(f"/api/jobs/{job['id']}").json()["status"] == "completed"
        assert (
            client.get(f"/api/jobs/{job['id']}/artifacts/annotated").headers["content-type"]
            == "image/jpeg"
        )
        assert client.get(f"/api/jobs/{job['id']}/artifacts/json").json()["detections"]
        compared = client.post(
            "/api/analyze/compare", json={"a": images[0].name, "b": images[1].name}
        )
        result = service.wait(compared.json()["id"])
        assert result["result"]["comparison"]["changes"][0]["kind"] == "moved"
        assert len(client.get("/api/jobs").json()) == 2


def test_file_serving_supports_ranges(settings, service, clip):
    with TestClient(create_app(settings, service)) as client:
        response = client.get(
            "/api/file", params={"path": clip.name}, headers={"Range": "bytes=0-31"}
        )
        assert response.status_code == 206
        assert len(response.content) == 32


def test_workspace_boundary_symlinks_and_output_are_not_exposed(
    settings, service, images, tmp_path
):
    (settings.workspace / "outside").symlink_to(tmp_path, target_is_directory=True)
    (settings.workspace / "secret.jpg").symlink_to(settings.output / "results.sqlite3")
    with TestClient(create_app(settings, service)) as client:
        for path in ("../results/results.sqlite3", str(settings.output), "outside", "secret.jpg"):
            response = client.get(
                "/api/tree" if path == "outside" else "/api/file", params={"path": path}
            )
            assert response.status_code == 400
        names = [entry["name"] for entry in client.get("/api/tree").json()["entries"]]
        assert "outside" not in names
        assert "secret.jpg" not in names
        assert client.post("/api/analyze/image", json={"path": "../outside.jpg"}).status_code == 400
        assert client.get("/api/jobs/missing").status_code == 404
        assert client.get("/api/file", params={"path": "missing.jpg"}).status_code == 404


def test_cross_origin_and_untrusted_hosts_are_rejected(settings, service):
    with TestClient(create_app(settings, service)) as client:
        assert (
            client.post(
                "/api/analyze/image",
                json={"path": "a.jpg"},
                headers={"origin": "https://evil.example"},
            ).status_code
            == 403
        )
        assert client.get("/api/tree", headers={"host": "evil.example"}).status_code == 400


def test_configured_lan_hosts_support_browsing_and_same_origin_settings(settings, service, images):
    settings.allowed_hosts = ["192.168.68.68", "reowork.lan"]
    with TestClient(create_app(settings, service), base_url="http://192.168.68.68:8000") as client:
        assert client.get("/api/tree").status_code == 200
        assert client.get("/api/file", params={"path": images[0].name}).status_code == 200
        response = client.patch(
            "/api/config",
            json={"analyze_videos": False},
            headers={"Origin": "http://192.168.68.68:8000"},
        )
        assert response.status_code == 200
        assert response.json()["analyze_videos"] is False
        assert client.get("/api/config", headers={"Host": "reowork.lan:8000"}).status_code == 200
        assert client.get("/api/config", headers={"Host": "192.168.68.69:8000"}).status_code == 400


def test_wildcard_hosts_allow_any_request_host_but_not_cross_origin_updates(settings, service):
    settings.allowed_hosts = Settings.model_validate(
        {**settings.model_dump(), "allowed_hosts": ["*"]}
    ).allowed_hosts
    with TestClient(create_app(settings, service), base_url="http://unlisted.lan:8000") as client:
        assert client.get("/api/tree").status_code == 200
        assert (
            client.patch(
                "/api/config",
                json={"analyze_videos": True},
                headers={"Origin": "http://unlisted.lan:8000"},
            ).status_code
            == 200
        )
        assert (
            client.patch(
                "/api/config",
                json={"analyze_videos": False},
                headers={"Origin": "http://other.lan:8000"},
            ).status_code
            == 403
        )
        assert service.settings.analyze_videos is True


@pytest.mark.parametrize(
    "origin",
    [
        "http://evil.example",
        "http://192.168.68.68:8001",
        "https://192.168.68.68:8000",
        "http://127.0.0.1:8000",
        "http://user@192.168.68.68:8000",
        "http://192.168.68.68:8000/path",
        "null",
        "http://[invalid",
    ],
)
def test_lan_requests_reject_foreign_or_malformed_browser_origins(settings, service, origin):
    settings.allowed_hosts = ["192.168.68.68"]
    with TestClient(create_app(settings, service), base_url="http://192.168.68.68:8000") as client:
        assert (
            client.patch(
                "/api/config", json={"analyze_videos": False}, headers={"Origin": origin}
            ).status_code
            == 403
        )
        assert service.settings.analyze_videos is True


def test_gmail_disabled_status_does_not_require_authentication(settings, service):
    with TestClient(create_app(settings, service)) as client:
        assert client.get("/api/gmail").json() == {"enabled": False}


def test_video_toggle_blocks_manual_analysis_and_survives_restart(
    settings, service, images, clip, detector
):
    with TestClient(create_app(settings, service)) as client:
        assert (
            client.patch("/api/config", json={"analyze_videos": False}).json()["analyze_videos"]
            is False
        )
        response = client.post("/api/analyze/video", json={"path": clip.name})
        assert response.status_code == 400
        assert "disabled" in response.json()["detail"]
        image = client.post("/api/analyze/image", json={"path": images[0].name})
        assert service.wait(image.json()["id"])["status"] == "completed"
    fresh = Settings(workspace=settings.workspace, output=settings.output)
    restarted = AnalysisService(fresh, detector)
    with TestClient(create_app(fresh, restarted)) as client:
        assert client.get("/api/config").json()["analyze_videos"] is False
        assert client.patch("/api/config", json={"analyze_videos": True}).status_code == 200
        video = client.post("/api/analyze/video", json={"path": clip.name})
        assert video.status_code == 202
        assert restarted.wait(video.json()["id"])["status"] == "completed"


def test_video_settings_validation_and_cross_origin_protection(settings, service):
    with TestClient(create_app(settings, service)) as client:
        for body in ({}, {"analyze_videos": "false"}, {"analyze_videos": False, "model": "other"}):
            assert client.patch("/api/config", json=body).status_code == 422
        assert (
            client.patch(
                "/api/config",
                json={"analyze_videos": False},
                headers={"Origin": "https://evil.example"},
            ).status_code
            == 403
        )
        assert client.get("/api/config").json()["analyze_videos"] is True


def test_nested_output_directory_is_hidden(settings, detector):
    from reowork.pipeline import AnalysisService

    settings.output = settings.workspace / "output"
    nested = AnalysisService(settings, detector)
    with TestClient(create_app(settings, nested)) as client:
        assert client.get("/api/tree").json()["entries"] == []
        assert client.get("/api/tree", params={"path": "output"}).status_code == 400


def test_config_exposes_device_and_queue_depth(settings, service):
    with TestClient(create_app(settings, service)) as client:
        data = client.get("/api/config").json()
        assert data["video_encoder"] == "libx264"
        assert data["queue_depth"] == 0
        assert set(data["device"]) >= {"configured", "active", "cuda_available"}


def test_cancel_endpoint_handles_unknown_completed_and_queued_jobs(settings, service, images):
    import threading

    with TestClient(create_app(settings, service)) as client:
        assert client.post("/api/jobs/missing/cancel").status_code == 404
        done = client.post("/api/analyze/image", json={"path": images[0].name}).json()
        service.wait(done["id"])
        assert client.post(f"/api/jobs/{done['id']}/cancel").status_code == 409

        gate = threading.Event()
        blocker = service.executor.submit(gate.wait)
        queued = client.post("/api/analyze/image", json={"path": images[1].name}).json()
        try:
            response = client.post(f"/api/jobs/{queued['id']}/cancel")
            assert response.status_code == 202
        finally:
            gate.set()
            blocker.result()
        with pytest.raises(RuntimeError, match="Cancelled"):
            service.wait(queued["id"])
