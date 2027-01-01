import struct
import threading

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from reowork.api.app import create_app
from reowork.masks import MAX_MASK_BYTES, MaskStore, decode_mask, filter_detections
from reowork.models import Detection
from reowork.watcher import DirectoryWatcher


def png(pixels):
    ok, encoded = cv2.imencode(".png", pixels)
    assert ok
    return encoded.tobytes()


def left_mask():
    pixels = np.zeros((100, 150), dtype=np.uint8)
    pixels[:, :60] = 255
    return png(pixels)


def nvr_images(settings, images, camera="00", folder=""):
    directory = settings.workspace / folder
    directory.mkdir(exist_ok=True, parents=True)
    paths = []
    for second, image in zip((10, 20), images, strict=True):
        path = directory / f"NVR_{camera}_202610290800{second}.jpg"
        path.write_bytes(image.read_bytes())
        paths.append(path)
    return paths


def test_mask_persistence_normalization_delete_and_safe_camera_ids(settings):
    store = MaskStore(settings.output)
    rgba = np.zeros((10, 20, 4), dtype=np.uint8)
    rgba[:, :, 3] = 255
    rgba[:, :10, :3] = 180
    mask = store.save("CON", png(rgba))
    restored = MaskStore(settings.output)
    assert np.array_equal(restored.get("CON").pixels, mask.pixels)
    assert set(np.unique(mask.pixels)) == {0, 255}
    restored.save("con", left_mask())
    assert restored.list() == ["CON", "con"]
    assert restored.get("CON").digest != restored.get("con").digest
    assert restored.get("missing") is None
    restored.delete("CON")
    restored.delete("CON")
    assert restored.list() == ["con"]
    for camera in ("../outside", "a/b", ".", "", "a" * 65):
        with pytest.raises(ValueError, match="camera ID"):
            store.save(camera, left_mask())


def test_mask_rejects_invalid_empty_transparent_and_oversized_pngs():
    invalid = [
        b"not png",
        png(np.zeros((10, 10), dtype=np.uint8)),
        png(np.full((10, 10, 4), (255, 255, 255, 0), dtype=np.uint8)),
        png(np.ones((10, 10), dtype=np.uint16) * 65535),
        b"x" * (MAX_MASK_BYTES + 1),
    ]
    oversized = bytearray(left_mask())
    oversized[16:24] = struct.pack(">II", 20_000, 20_000)
    invalid.append(bytes(oversized))
    for content in invalid:
        with pytest.raises(ValueError):
            decode_mask(content)


def test_center_filter_scales_mask_and_keeps_boxes_overlapping_mask():
    mask = decode_mask(left_mask())
    detections = [
        Detection(label="person", confidence=0.9, bbox=(10, 10, 50, 50)),
        Detection(label="car", confidence=0.9, bbox=(100, 10, 200, 50)),
        Detection(label="dog", confidence=0.9, bbox=(299, 199, 310, 210)),
    ]
    assert [d.label for d in filter_detections(detections, mask, (300, 200))] == ["car", "dog"]


def test_masks_filter_both_comparison_images_in_watcher_and_share_across_folders(
    settings, service, images
):
    service.masks.save("00", left_mask())
    watcher = DirectoryWatcher(settings, service)
    for path in nvr_images(settings, images):
        watcher._process(path)
    compared = next(job for job in service.store.recent() if job["reference"] is not None)
    assert compared["result"]["detections"] == []
    assert compared["result"]["comparison"]["changes"] == []
    assert compared["result"]["masks"] == {"00": service.masks.get("00").digest}
    assert service.store.camera_activity() == []
    other_folder = nvr_images(settings, images, folder="other")[0]
    assert service.wait(service.submit("image", other_folder)["id"])["result"]["detections"] == []
    different_camera = nvr_images(settings, images, camera="01")[0]
    assert service.wait(service.submit("image", different_camera)["id"])["result"]["detections"]


def test_mask_edits_and_delete_invalidate_cache_but_do_not_rewrite_history(
    settings, service, images
):
    before, after = nvr_images(settings, images)
    initial = service.wait(service.submit("compare", after, before)["id"])
    service.masks.save("00", left_mask())
    masked = service.wait(service.submit("compare", after, before)["id"])
    assert initial["id"] != masked["id"]
    assert service.submit("compare", after, before)["id"] == masked["id"]
    assert masked["result"]["comparison"]["changes"] == []
    service.masks.save("00", png(np.full((100, 150), 255, dtype=np.uint8)))
    edited = service.wait(service.submit("compare", after, before)["id"])
    assert edited["id"] != masked["id"]
    assert service.store.get(initial["id"])["result"] == initial["result"]
    service.masks.delete("00")
    assert service.submit("compare", after, before)["id"] == initial["id"]


def test_mask_changes_while_queued_fail_explicitly(settings, service, images):
    path = nvr_images(settings, images)[0]
    gate = threading.Event()
    blocker = service.executor.submit(gate.wait)
    try:
        job = service.submit("image", path)
        service.masks.save("00", left_mask())
    finally:
        gate.set()
    blocker.result(timeout=5)
    with pytest.raises(RuntimeError, match="mask changed while queued"):
        service.wait(job["id"])
    assert service.wait(service.submit("image", path)["id"])["result"]["detections"] == []


def test_gmail_generic_images_and_video_do_not_use_masks(settings, service, images, clip):
    service.masks.save("00", left_mask())
    for path in [nvr_images(settings, images, folder="gmail/account")[0], images[0]]:
        result = service.wait(service.submit("image", path)["id"])["result"]
        assert result["detections"]
        assert result["masks"] == {}
    video = settings.workspace / "NVR_00_20261029080010.avi"
    video.write_bytes(clip.read_bytes())
    result = service.wait(service.submit("video", video)["id"])["result"]
    assert result["tracks"]
    assert result["masks"] == {}


def test_mixed_camera_comparisons_use_each_images_own_mask(settings, service, images):
    before = nvr_images(settings, images, camera="01")[0]
    after = nvr_images(settings, images, camera="00")[1]
    service.masks.save("00", left_mask())
    result = service.wait(service.submit("compare", after, before)["id"])["result"]
    assert result["detections"] == []
    assert result["comparison"]["changes"][0]["kind"] == "disappeared"


def test_mask_crud_camera_listing_and_request_validation(settings, service, images):
    path = nvr_images(settings, images)[0]
    service.wait(service.submit("image", path)["id"])
    with TestClient(create_app(settings, service)) as client:
        url = "/api/masks/00"
        assert client.get(url).status_code == 404
        camera_rows = client.get("/api/cameras").json()
        assert [
            {key: row[key] for key in ("camera_id", "name", "source", "has_mask", "build_video")}
            for row in camera_rows
        ] == [
            {
                "camera_id": "00",
                "name": None,
                "source": path.name,
                "has_mask": False,
                "build_video": False,
            }
        ]
        assert client.put(url, content=left_mask()).status_code == 415
        headers = {"Content-Type": "image/png"}
        assert client.put(url, content=left_mask(), headers=headers).status_code == 200
        assert client.get("/api/masks").json() == ["00"]
        assert client.get("/api/cameras").json()[0]["has_mask"] is True
        fetched = client.get(url)
        assert fetched.headers["content-type"] == "image/png"
        assert fetched.headers["cache-control"] == "no-store"
        assert decode_mask(fetched.content).digest == service.masks.get("00").digest
        assert client.put(url, content=b"broken", headers=headers).status_code == 400
        assert (
            client.put(url, content=b"x" * (MAX_MASK_BYTES + 1), headers=headers).status_code == 413
        )
        assert (
            client.put("/api/masks/a%5Cb", content=left_mask(), headers=headers).status_code == 400
        )
        assert client.delete(url, headers={"Origin": "http://evil.example"}).status_code == 403
        assert (
            client.put(
                url, content=left_mask(), headers={**headers, "Origin": "http://evil.example"}
            ).status_code
            == 403
        )
        assert client.get(url).status_code == 200
        assert client.delete(url).status_code == 204
        assert client.get(url).status_code == 404
        assert client.get("/api/masks").json() == []
        assert client.get("/api/cameras").json()[0]["has_mask"] is False
