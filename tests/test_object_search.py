import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from reowork.api.app import create_app
from reowork.models import Analysis, Detection, Investigation, Snapshot, Track
from reowork.store import Store


def detection(label):
    return Detection(label=label, confidence=0.9, bbox=(0, 0, 10, 10))


def save(
    store,
    identity,
    stamp="20261108044000",
    labels=("dog",),
    *,
    source=None,
    camera="02",
    timezone="UTC",
    created=None,
    snapshots=None,
    kind="image",
    tracks=None,
    fps=None,
    artifacts=None,
    provenance="camera_clock",
):
    source = source or f"yard/NVR_02_{stamp}.jpg"
    store.create(identity, identity, kind, source, None, camera, stamp, timezone, provenance)
    if created:
        with store.connection() as db:
            db.execute("UPDATE jobs SET created_at=? WHERE id=?", (created, identity))
    report = Analysis(
        id=identity,
        kind=kind,
        source=source,
        detections=[detection(label) for label in labels],
        tracks=tracks or [],
        fps=fps,
        artifacts=artifacts or {},
        investigation=Investigation(window_start=stamp, captured_at=stamp, snapshots=snapshots)
        if snapshots
        else None,
    )
    store.finish(report)
    return report


def search(store, **kwargs):
    return store.search_objects(start="2026-11-01", end="2026-11-30", **kwargs)


def test_every_snapshot_saved_capture_and_zero_detection_overlap(service):
    store = service.store
    first = "yard/NVR_02_20261108043000.jpg"
    save(store, "old", source=first, created="2026-11-08T01:00:00Z")
    save(
        store,
        "new",
        created="2026-11-08T02:00:00Z",
        snapshots=[
            Snapshot(source=first, captured_at="20261107043000", detections=[]),
            Snapshot(
                source="yard/snapshot.jpg",
                captured_at="20261108043500",
                detections=[detection("cat"), detection("cat")],
            ),
            Snapshot(
                source="yard/third.jpg",
                captured_at="20261108044000",
                detections=[detection("person")],
            ),
        ],
    )
    assert not search(store, label="dog").items
    animals = search(store, category="animals").items
    assert len(animals) == 1
    assert animals[0].source == "yard/snapshot.jpg"
    assert animals[0].artifact is None
    assert animals[0].detections[0].count == 2
    assert len(search(store).items) == 2
    store.delete_job("new")
    assert search(store, label="dog").items[0].job_id == "old"


def test_duplicate_resolved_before_date_filter_and_stable_tie(service):
    store = service.store
    source = "yard/NVR_02_20261108044000.jpg"
    for identity, stamp in (("a", "20261108044000"), ("b", "20261201044000")):
        save(store, identity, stamp, source=source, created="2026-11-09T00:00:00Z")
    assert not search(store).items
    store.delete_job("b")
    assert search(store).items[0].job_id == "a"


def test_camera_identity_keeps_same_source_and_saved_mapping(service):
    store = service.store
    save(store, "one", source="yard/snapshot.jpg", camera="01")
    save(store, "two", source="yard/snapshot.jpg", camera="02")
    assert len(search(store).items) == 2
    assert search(store, camera="01").items[0].job_id == "one"
    store.set_camera_name("01", "Renamed")
    assert search(store, camera="01").items[0].job_id == "one"


@pytest.mark.parametrize(
    "fps,expected", [(10, (1.0, 3.0)), (None, (None, None)), (0, (None, None))]
)
def test_video_tracks_once_per_clip_and_missing_offsets(service, fps, expected):
    store = service.store
    save(
        store,
        "clip",
        kind="video",
        source="yard/clip.mp4",
        fps=fps,
        tracks=[
            Track(track_id=7, label="dog", first_frame=10, last_frame=30),
            Track(track_id=8, label="dog", first_frame=40, last_frame=50),
            Track(track_id=9, label="car", first_frame=1, last_frame=5),
        ],
    )
    item = search(store, label="dog").items[0]
    assert item.kind == "video"
    assert item.detections[0].count == 2
    assert len(item.offsets) == 2
    assert (item.offsets[0].start_seconds, item.offsets[0].end_seconds) == expected
    assert item.offsets[0].track_id == 7


def test_retention_fallback_and_noncompleted_are_not_searchable(service):
    store = service.store
    for identity in ("a", "b", "c"):
        save(store, identity, created=f"2026-11-08T0{ord(identity) - 96}:00:00Z")
    assert search(store).items[0].job_id == "c"
    store.fail("c", "failed")
    assert search(store).items[0].job_id == "b"
    store.delete_job("b")
    assert search(store).items[0].job_id == "a"
    store.cancelled("a")
    assert not search(store).items


def test_filter_bound_cursor_and_deterministic_pages(service):
    store = service.store
    for identity in ("a", "b", "c"):
        save(store, identity, source=f"yard/{identity}.jpg", created="2026-11-08T01:00:00Z")
    first = search(store, limit=1)
    second = search(store, limit=1, cursor=first.next_cursor)
    third = search(store, limit=1, cursor=second.next_cursor)
    assert [page.items[0].job_id for page in (first, second, third)] == ["c", "b", "a"]
    assert third.next_cursor is None
    for kwargs in (
        {"label": "cat", "limit": 1},
        {"camera": "01", "limit": 1},
        {"limit": 2},
    ):
        with pytest.raises(ValueError, match="cursor"):
            search(store, cursor=first.next_cursor, **kwargs)
    for cursor in ("not-base64!", "e30=", "bnVsbA=="):
        with pytest.raises(ValueError, match="cursor"):
            search(store, cursor=cursor)


@pytest.mark.parametrize(
    "stamp,zone,expected",
    [
        ("20261107010000", "America/New_York", True),
        ("20261105010000", "America/New_York", False),
        ("20261109010000", "Pacific/Kiritimati", True),
        ("20261108013000", "America/New_York", True),
    ],
)
def test_default_three_inclusive_camera_local_dates(service, stamp, zone, expected):
    save(service.store, "local", stamp, timezone=zone)
    result = service.store.search_objects(now=datetime(2026, 11, 9, 2, tzinfo=UTC))
    assert bool(result.items) == expected


def test_dst_nonexistent_time_and_invalid_metadata_reported(service):
    store = service.store
    save(store, "gap", "20260308023000", timezone="America/New_York")
    save(store, "invalid", "20261108044000", source="yard/invalid.jpg", timezone="not/a/zone")
    save(store, "missing", "", source="yard/missing.jpg", camera=None)
    result = search(store)
    assert result.items == []
    assert result.coverage.unsearchable_sources == 3
    assert any("metadata" in note for note in result.coverage.notes)


def test_unassigned_saved_time_is_searchable_and_provenance_preserved(service):
    save(service.store, "unassigned", source="plain.jpg", camera=None, provenance="file_mtime")
    item = search(service.store).items[0]
    assert item.camera_id is None
    assert item.capture_time_source == "file_mtime"


def test_backfill_versioned_idempotent_and_malformed_legacy_safe(settings, service):
    store = service.store
    save(store, "good")
    save(store, "video", kind="video", source="yard/clip.mp4")
    with store.connection() as db:
        db.execute("UPDATE jobs SET result='not json' WHERE id='video'")
        for table in (
            "object_observations",
            "object_labels",
            "object_offsets",
            "object_index_jobs",
        ):
            db.execute(f"DELETE FROM {table}")
        db.execute("DELETE FROM maintenance WHERE key='object_search_v1'")
        db.execute("DELETE FROM maintenance WHERE key='camera_detection_summaries_v1'")
    reopened = Store(settings.output)
    assert search(reopened).items[0].job_id == "good"
    assert search(reopened).coverage.unsearchable_sources == 1
    with reopened.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM object_observations").fetchone()[0] == 2
    Store(settings.output)
    assert search(reopened).coverage.unsearchable_sources == 1


def test_backfill_interruption_resumes_bounded_batches(settings, service, monkeypatch):
    from reowork import object_search

    store = service.store
    save(store, "good")
    with store.connection() as db:
        db.execute("DELETE FROM object_index_jobs")
        db.execute("DELETE FROM maintenance WHERE key='object_search_v1'")
    original = object_search.index

    def interrupted(db, row):
        original(db, row)
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(object_search, "index", interrupted)
        with pytest.raises(RuntimeError, match="interrupted"):
            Store(settings.output)
    reopened = Store(settings.output)
    assert len(search(reopened).items) == 1


def test_search_never_reads_report_json_or_invokes_detector(
    settings, service, detector, monkeypatch
):
    store = service.store
    save(store, "saved", labels=("dog", "custom label"))
    original = Store.connection

    @contextmanager
    def restricted(self):
        with original(self) as db:
            db.set_authorizer(
                lambda action, table, column, *_: (
                    sqlite3.SQLITE_DENY
                    if action == sqlite3.SQLITE_READ and table == "jobs" and column == "result"
                    else sqlite3.SQLITE_OK
                )
            )
            yield db

    monkeypatch.setattr(Store, "connection", restricted)
    with TestClient(create_app(settings, service)) as client:
        assert client.get("/api/search/objects?start=2026-11-01&end=2026-11-30").status_code == 200
        labels = client.get("/api/search/object-labels").json()
        assert "custom label" in labels["labels"] and "toothbrush" in labels["labels"]
        assert {group["value"] for group in labels["groups"]} == {
            "all",
            "people",
            "animals",
            "vehicles",
        }
        assert (
            client.get("/api/search/objects", headers={"Origin": "https://evil.test"}).status_code
            == 403
        )
    assert detector.calls == detector.starts == 0


@pytest.mark.parametrize(
    "query",
    [
        "start=2026-11-30&end=2026-11-01",
        "start=20261101",
        "start=2026-13-01",
        "label=dog&category=animals",
        "cursor=nope",
        "limit=101",
        "limit=0",
        "category=unknown",
    ],
)
def test_api_validation(settings, service, query):
    with TestClient(create_app(settings, service)) as client:
        assert client.get(f"/api/search/objects?{query}").status_code in (400, 422)


def test_artifact_missing_traversal_and_symlink_are_safe(settings, service):
    store = service.store
    save(store, "good", artifacts={"annotated": "image.jpg"})
    directory = settings.output / "good"
    directory.mkdir()
    (directory / "image.jpg").write_bytes(b"image")
    assert search(store).items[0].artifact_available
    (directory / "image.jpg").unlink()
    assert not search(store).items[0].artifact_available
    outside = settings.workspace / "secret.jpg"
    outside.write_bytes(b"private")
    (directory / "image.jpg").symlink_to(outside)
    assert not search(store).items[0].artifact_available
    save(store, "escape", source="yard/escape.jpg", artifacts={"annotated": str(outside)})
    assert not search(store).items[0].artifact_available
    with TestClient(create_app(settings, service)) as client:
        assert client.get("/api/jobs/good/artifacts/annotated").status_code == 404
        assert client.get("/api/jobs/escape/artifacts/annotated").status_code == 404


def test_null_malformed_tracks_and_fps_backfill(settings, service):
    store = service.store
    report = save(store, "legacy", kind="video", source="yard/clip.mp4")
    saved = report.model_dump()
    saved["tracks"] = [
        None,
        {},
        {"label": []},
        {"label": "dog", "first_frame": "bad", "last_frame": 4, "track_id": 2**70},
    ]
    saved["fps"] = None
    with store.connection() as db:
        db.execute("UPDATE jobs SET result=? WHERE id='legacy'", (json.dumps(saved),))
        db.execute("DELETE FROM object_index_jobs")
        db.execute("DELETE FROM maintenance WHERE key='object_search_v1'")
    reopened = Store(settings.output)
    item = search(reopened).items[0]
    assert item.offsets[0].start_seconds is None
    assert item.offsets[0].track_id is None


@pytest.mark.parametrize("fps,frame", [(10**500, 1), (1e-320, 1e308)])
def test_nonfinite_legacy_offsets_are_unavailable(settings, service, fps, frame):
    store = service.store
    report = save(store, "legacy", kind="video", source="yard/clip.mp4")
    saved = report.model_dump()
    saved["tracks"] = [{"label": "dog", "first_frame": frame, "last_frame": frame}]
    saved["fps"] = fps
    with store.connection() as db:
        db.execute("UPDATE jobs SET result=? WHERE id='legacy'", (json.dumps(saved),))
        db.execute("DELETE FROM object_index_jobs")
        db.execute("DELETE FROM maintenance WHERE key='object_search_v1'")
    reopened = Store(settings.output)
    item = search(reopened).items[0]
    assert item.offsets[0].start_seconds is None
    assert item.offsets[0].end_seconds is None


def test_prior_snapshot_uses_its_date_not_current_job_date(service):
    store = service.store
    save(
        store,
        "window",
        snapshots=[
            Snapshot(
                source="yard/prior.jpg",
                captured_at="20261107235959",
                detections=[detection("dog")],
            ),
            Snapshot(
                source="yard/current.jpg",
                captured_at="20261108000001",
                detections=[detection("person")],
            ),
        ],
        artifacts={"lookback-0": "lookback-0.jpg", "lookback-1": "lookback-1.jpg"},
    )
    result = store.search_objects(start="2026-11-07", end="2026-11-07")
    assert [item.source for item in result.items] == ["yard/prior.jpg"]
    assert result.items[0].captured_at == "20261107235959"
    assert result.items[0].artifact == "lookback-0"
    assert not result.items[0].artifact_available
    assert len(store.search_objects(end="2026-11-07").items) == 1
    assert len(store.search_objects(start="2026-11-08").items) == 1


def test_search_index_and_completed_result_rollback_together(service, monkeypatch):
    from reowork import object_search

    store = service.store
    source = "yard/NVR_02_20261108044000.jpg"
    store.create("pending", "pending", "image", source, None)
    original = object_search.index

    def fail(db, row):
        original(db, row)
        raise RuntimeError("Index failed")

    with monkeypatch.context() as patch:
        patch.setattr(object_search, "index", fail)
        with pytest.raises(RuntimeError, match="Index failed"):
            store.finish(
                Analysis(id="pending", source=source, kind="image", detections=[detection("dog")])
            )
    assert store.get("pending")["status"] == "queued"
    assert store.get("pending")["result"] is None
    with store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM object_observations").fetchone()[0] == 0


def test_legacy_timezone_defaults_are_not_invented_for_search(settings, service):
    store = service.store
    save(store, "legacy")
    with store.connection() as db:
        db.execute("ALTER TABLE camera_analyses DROP COLUMN timezone")
        db.execute("ALTER TABLE camera_analyses DROP COLUMN capture_time_source")
        db.execute("DELETE FROM object_capture_metadata")
        db.execute("DELETE FROM object_index_jobs")
        db.execute("DELETE FROM maintenance WHERE key='object_search_v1'")
    reopened = Store(settings.output)
    result = search(reopened)
    assert result.items == []
    assert result.coverage.unsearchable_sources == 1
    assert search(reopened, camera="02").coverage.unsearchable_sources == 1
    assert search(Store(settings.output)).coverage.unsearchable_sources == 1


def test_latest_lookup_uses_identity_index(service):
    with service.store.connection() as db:
        plan = " ".join(
            row["detail"]
            for row in db.execute(
                "EXPLAIN QUERY PLAN SELECT 1 FROM object_observations "
                "WHERE camera_key=? AND source=? AND (created_at,job_id,ordinal)>(?,?,?)",
                ("02", "yard/a.jpg", "2026-11-08", "a", 0),
            )
        )
    assert "SEARCH object_observations USING COVERING INDEX object_identity" in plan


@pytest.mark.parametrize("tracks", [None, {}, "invalid"])
def test_missing_video_tracks_are_unsearchable_without_blocking_backfill(settings, service, tracks):
    store = service.store
    report = save(store, "legacy", kind="video", source="yard/clip.mp4")
    saved = report.model_dump()
    saved["tracks"] = tracks
    with store.connection() as db:
        db.execute("UPDATE jobs SET result=? WHERE id='legacy'", (json.dumps(saved),))
        db.execute("DELETE FROM object_index_jobs")
        db.execute("DELETE FROM maintenance WHERE key='object_search_v1'")
    result = search(Store(settings.output))
    assert not result.items
    assert result.coverage.unsearchable_sources == 1


def test_corrupt_newest_report_suppresses_stale_positive_and_deletion_restores(settings, service):
    store = service.store
    save(store, "old", created="2026-11-08T01:00:00Z")
    save(store, "new", created="2026-11-08T02:00:00Z")
    with store.connection() as db:
        db.execute("UPDATE jobs SET result='invalid' WHERE id='new'")
        db.execute("DELETE FROM object_index_jobs")
        db.execute("DELETE FROM maintenance WHERE key='object_search_v1'")
    reopened = Store(settings.output)
    assert not search(reopened).items
    assert search(reopened).coverage.unsearchable_sources == 1
    reopened.delete_job("new")
    assert search(reopened).items[0].job_id == "old"


def test_windows_source_spelling_has_stable_identity_and_saved_time(service):
    store = service.store
    save(store, "old", source="yard/snapshot.jpg", created="2026-11-08T01:00:00Z")
    save(store, "new", source="yard\\snapshot.jpg", created="2026-11-08T02:00:00Z")
    result = search(store)
    assert len(result.items) == 1
    assert result.items[0].job_id == "new"
    assert result.items[0].source == "yard/snapshot.jpg"
    assert result.items[0].captured_at == "20261108044000"


def test_artifact_job_directory_cannot_redirect_to_another_job(settings, service):
    store = service.store
    save(store, "redirected", artifacts={"annotated": "image.jpg"})
    other = settings.output / "other"
    other.mkdir()
    (other / "image.jpg").write_bytes(b"other job")
    (settings.output / "redirected").symlink_to(other, target_is_directory=True)
    assert not search(store).items[0].artifact_available
    with TestClient(create_app(settings, service)) as client:
        assert client.get("/api/jobs/redirected/artifacts/annotated").status_code == 404
