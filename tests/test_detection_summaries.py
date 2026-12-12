import json
import sqlite3
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from reowork.api.app import create_app
from reowork.models import Analysis, Detection, Investigation, Snapshot
from reowork.store import Store


def detection(label):
    return Detection(label=label, confidence=0.9, bbox=(10, 10, 40, 40))


def save(store, identity, timestamp, labels):
    source = f"yard/NVR_02_{timestamp}.jpg"
    store.create(identity, identity, "image", source, None)
    result = Analysis(
        id=identity,
        kind="image",
        source=source,
        detections=[detection(label) for label in labels],
    )
    store.finish(result)
    return result


def test_summary_backfill_is_one_time_and_preserves_saved_reports(settings, service, monkeypatch):
    store = service.store
    save(store, "old", "20261108043000", ["person"])
    save(store, "new", "20261108044000", ["cat", "cat"])
    originals = store.recent()
    with store.connection() as db:
        db.execute("DROP TABLE camera_detection_summaries")
    reopened = Store(settings.output)
    assert reopened.recent() == originals
    assert reopened.camera_detections()[0].job_id == "new"
    assert reopened.camera_detections("people")[0].job_id == "old"

    def unexpected(*args):
        raise AssertionError("Existing reports must not be reindexed on another restart")

    monkeypatch.setattr(Store, "_index_camera_detections", staticmethod(unexpected))
    again = Store(settings.output)
    assert again.camera_detections("animals")[0].detections[0].count == 2


def test_failed_backfill_does_not_commit_partial_index_and_can_retry(
    settings, service, monkeypatch
):
    store = service.store
    save(store, "first", "20261108043000", ["person"])
    save(store, "second", "20261108044000", ["cat"])
    originals = store.recent()
    with store.connection() as db:
        db.execute("DROP TABLE camera_detection_summaries")
    original = Store._index_camera_detections

    def fail(db, report, created_at):
        original(db, report, created_at)
        raise RuntimeError("Interrupted migration")

    with monkeypatch.context() as patch:
        patch.setattr(Store, "_index_camera_detections", staticmethod(fail))
        with pytest.raises(RuntimeError, match="Interrupted migration"):
            Store(settings.output)
    assert store.recent() == originals
    with store.connection() as db:
        assert (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='camera_detection_summaries'"
            ).fetchone()
            is None
        )
    reopened = Store(settings.output)
    assert reopened.camera_detections()[0].job_id == "second"
    assert reopened.camera_detections("people")[0].job_id == "first"


def test_summary_preserves_category_specific_snapshots_and_excludes_other_views(service):
    store = service.store
    source = "yard/NVR_02_20261108044000.jpg"
    store.create("window", "window", "image", source, None)
    result = Analysis(
        id="window",
        kind="image",
        source=source,
        investigation=Investigation(
            window_start="20261108043000",
            captured_at="20261108044000",
            snapshots=[
                Snapshot(
                    source="yard/NVR_02_20261108043500.jpg",
                    captured_at="20261108043500",
                    detections=[detection("person"), detection("person")],
                ),
                Snapshot(
                    source=source, captured_at="20261108044000", detections=[detection("cat")]
                ),
                Snapshot(
                    source="other/NVR_02_20261108044100.jpg",
                    captured_at="20261108044100",
                    detections=[detection("person")],
                ),
                Snapshot(
                    source="yard/NVR_01_20261108044200.jpg",
                    captured_at="20261108044200",
                    detections=[detection("person")],
                ),
            ],
        ),
    )
    store.finish(result)
    assert store.camera_detections()[0].source == source
    assert store.camera_detections("animals")[0].artifact == "lookback-1"
    people = store.camera_detections("people")[0]
    assert people.source == result.investigation.snapshots[0].source
    assert people.artifact == "lookback-0"
    assert people.detections[0].count == 2
    assert store.camera_detections("vehicles") == []


def test_refresh_reads_never_access_full_report_json(settings, service, monkeypatch):
    store = service.store
    save(store, "indexed", "20261108044000", ["person", "car", "cat"])
    original_connection = Store.connection

    @contextmanager
    def restricted_connection(self):
        with original_connection(self) as db:

            def authorize(action, table, column, database, trigger):
                return (
                    sqlite3.SQLITE_DENY
                    if action == sqlite3.SQLITE_READ and table == "jobs" and column == "result"
                    else sqlite3.SQLITE_OK
                )

            db.set_authorizer(authorize)
            yield db

    monkeypatch.setattr(Store, "connection", restricted_connection)
    reopened = Store(settings.output)
    for category in ("all", "people", "vehicles", "animals"):
        assert reopened.camera_detections(category)[0].job_id == "indexed"
    assert reopened.cameras() == {"02": "yard/NVR_02_20261108044000.jpg"}
    assert reopened.recent_summaries()[0].id == "indexed"
    with pytest.raises(sqlite3.DatabaseError, match="result"):
        reopened.get("indexed")


def test_latest_summary_lookup_uses_ordered_index_and_tied_job_order(service):
    store = service.store
    for identity in ("b", "a"):
        source = "yard/NVR_02_20261108044000.jpg"
        store.create(identity, identity, "image", source, None)
        with store.connection() as db:
            db.execute(
                "UPDATE jobs SET created_at='2026-11-08T02:40:00.000Z' WHERE id=?", (identity,)
            )
        store.finish(
            Analysis(id=identity, kind="image", source=source, detections=[detection("person")])
        )
    assert store.camera_detections("people")[0].job_id == "b"
    with store.connection() as db:
        plan = " ".join(
            row["detail"]
            for row in db.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM camera_detection_summaries "
                "WHERE camera_id=? AND category=? "
                "ORDER BY captured_at DESC,created_at DESC,job_id DESC LIMIT 1",
                ("02", "people"),
            )
        )
    assert "SEARCH camera_detection_summaries USING INDEX camera_detection_latest" in plan
    assert "TEMP B-TREE" not in plan
    store.delete_job("b")
    assert store.camera_detections("people")[0].job_id == "a"
    store.fail("a", "Result unavailable")
    assert store.camera_detections() == []


def test_result_and_detection_summary_commit_or_rollback_together(service, monkeypatch):
    store = service.store
    source = "yard/NVR_02_20261108044000.jpg"
    store.create("pending", "pending", "image", source, None)
    result = Analysis(id="pending", kind="image", source=source, detections=[detection("person")])
    original = Store._index_camera_detections

    def fail(db, report, created_at):
        original(db, report, created_at)
        raise RuntimeError("Index write failed")

    with monkeypatch.context() as patch:
        patch.setattr(Store, "_index_camera_detections", staticmethod(fail))
        with pytest.raises(RuntimeError, match="Index write failed"):
            store.finish(result)
    assert store.get("pending")["status"] == "queued"
    assert store.get("pending")["result"] is None
    assert store.camera_detections() == []
    store.finish(result)
    assert store.camera_detections()[0].job_id == "pending"


def test_summary_listing_omits_results_and_keeps_existing_job_api(settings, service):
    store = service.store
    save(store, "first", "20261108043000", ["person"])
    save(store, "second", "20261108044000", ["car"])
    with TestClient(create_app(settings, service)) as client:
        response = client.get("/api/jobs?summary=true&limit=1")
        assert response.status_code == 200
        summary = response.json()
        assert len(summary) == 1
        assert "result" not in summary[0] and "fingerprint" not in summary[0]
        assert summary[0]["reference"] is None
        complete = client.get("/api/jobs").json()
        assert complete[0]["result"]["detections"]
        assert client.get(f"/api/jobs/{summary[0]['id']}").json() == next(
            job for job in complete if job["id"] == summary[0]["id"]
        )
        assert len(response.content) < len(json.dumps(complete).encode())
        assert client.get("/api/jobs?summary=true&limit=0").status_code == 422
