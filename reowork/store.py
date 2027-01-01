import base64
import binascii
import json
import logging
import sqlite3
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from pydantic import ValidationError

from reowork import object_search
from reowork.config import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
from reowork.files import camera_capture
from reowork.masks import mask_camera
from reowork.models import (
    ActivityCategory,
    ActivityChange,
    Analysis,
    CameraActivity,
    CameraAnalysis,
    CameraAnalysisPage,
    CameraDetection,
    Detection,
    JobSummary,
    ObjectCount,
)

logger = logging.getLogger(__name__)

ACTIVITY_LABELS: dict[ActivityCategory, tuple[str, ...]] = {
    "all": (),
    "people": ("person",),
    "vehicles": ("car", "truck", "bus", "motorcycle", "bicycle", "train", "boat", "airplane"),
    "animals": (
        "bird",
        "cat",
        "dog",
        "horse",
        "sheep",
        "cow",
        "elephant",
        "bear",
        "zebra",
        "giraffe",
    ),
}


class Store:
    def __init__(self, output: Path):
        self.output = output
        output.mkdir(parents=True, exist_ok=True)
        self.database = output / "results.sqlite3"
        with self.connection() as db:
            existing_tables = {
                row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            db.executescript("""
                PRAGMA journal_mode=WAL;
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
                    kind TEXT NOT NULL, source TEXT NOT NULL, reference TEXT,
                    status TEXT NOT NULL, progress REAL NOT NULL DEFAULT 0,
                    stage TEXT NOT NULL DEFAULT 'queued', error TEXT, result TEXT,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );
                CREATE INDEX IF NOT EXISTS jobs_fingerprint ON jobs(fingerprint);
                CREATE INDEX IF NOT EXISTS jobs_recent ON jobs(created_at DESC,id DESC);
                CREATE TABLE IF NOT EXISTS detections (
                    job_id TEXT NOT NULL, label TEXT NOT NULL,
                    confidence REAL NOT NULL, bbox TEXT NOT NULL, track_id INTEGER
                );
                CREATE TABLE IF NOT EXISTS changes (
                    job_id TEXT NOT NULL, kind TEXT NOT NULL,
                    label TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS changes_activity ON changes(kind,label,job_id);
                CREATE TABLE IF NOT EXISTS snapshot_detections (
                    fingerprint TEXT PRIMARY KEY, detections TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );
                CREATE TABLE IF NOT EXISTS camera_names (
                    camera_id TEXT PRIMARY KEY, name TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS camera_videos (
                    camera_id TEXT PRIMARY KEY
                );
                CREATE TABLE IF NOT EXISTS camera_registry (
                    camera_id TEXT PRIMARY KEY, source TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS camera_analyses (
                    job_id TEXT PRIMARY KEY, camera_id TEXT NOT NULL,
                    captured_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS camera_analyses_camera
                    ON camera_analyses(camera_id,captured_at);
                CREATE TABLE IF NOT EXISTS camera_detection_summaries (
                    job_id TEXT NOT NULL, category TEXT NOT NULL, camera_id TEXT NOT NULL,
                    captured_at TEXT NOT NULL, created_at TEXT NOT NULL, source TEXT NOT NULL,
                    artifact TEXT NOT NULL, detections TEXT NOT NULL,
                    PRIMARY KEY(job_id,category)
                );
                CREATE INDEX IF NOT EXISTS camera_detection_latest
                    ON camera_detection_summaries(
                        camera_id,category,captured_at DESC,created_at DESC,job_id DESC
                    );
                CREATE TABLE IF NOT EXISTS maintenance (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runtime_settings (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS camera_profiles (
                    camera_id TEXT PRIMARY KEY, settings TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS camera_health (
                    camera_id TEXT PRIMARY KEY, received_at TEXT, analyzed_at TEXT, error TEXT
                );
                CREATE TABLE IF NOT EXISTS watcher_files (
                    root TEXT NOT NULL, path TEXT NOT NULL, stamp TEXT NOT NULL,
                    state TEXT NOT NULL, PRIMARY KEY(root,path)
                );
                CREATE TABLE IF NOT EXISTS application_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    analyze_videos INTEGER NOT NULL CHECK (analyze_videos IN (0, 1))
                );
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(snapshot_detections)")}
            if "created_at" not in columns:
                db.execute("ALTER TABLE snapshot_detections ADD COLUMN created_at TEXT")
                db.execute(
                    "UPDATE snapshot_detections SET created_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')"
                )
            history_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(camera_analyses)")
            }
            db.execute(
                "CREATE TABLE IF NOT EXISTS object_missing_metadata (job_id TEXT PRIMARY KEY)"
            )
            if (
                "camera_analyses" not in existing_tables
                or not {"timezone", "capture_time_source"} <= history_columns
            ):
                db.execute("INSERT OR IGNORE INTO object_missing_metadata SELECT id FROM jobs")
            for name, default in (("timezone", "UTC"), ("capture_time_source", "camera_clock")):
                if name not in history_columns:
                    db.execute(
                        f"ALTER TABLE camera_analyses ADD COLUMN {name} "
                        f"TEXT NOT NULL DEFAULT '{default}'"
                    )
            if (
                not {"camera_analyses", "camera_registry"} <= existing_tables
                or db.execute(
                    "SELECT 1 FROM maintenance WHERE key='camera_history_index_v1'"
                ).fetchone()
                is None
            ):
                for row in db.execute(
                    "SELECT id,kind,source FROM jobs WHERE kind IN ('image','compare','video') "
                    "ORDER BY created_at DESC,id DESC"
                ):
                    path = PurePosixPath(row["source"])
                    camera = mask_camera(path)
                    if (
                        camera is not None
                        and path.suffix.lower() in IMAGE_EXTENSIONS | VIDEO_EXTENSIONS
                    ):
                        db.execute(
                            "INSERT OR IGNORE INTO camera_analyses"
                            "(job_id,camera_id,captured_at) VALUES (?,?,?)",
                            (row["id"], camera, camera_capture(path)[1]),
                        )
                        if row["kind"] != "video" and path.suffix.lower() in IMAGE_EXTENSIONS:
                            db.execute(
                                "INSERT OR IGNORE INTO camera_registry VALUES (?,?)",
                                (camera, row["source"]),
                            )
                db.execute(
                    "INSERT OR REPLACE INTO maintenance VALUES ('camera_history_index_v1','1')"
                )
            if (
                "camera_detection_summaries" not in existing_tables
                or db.execute(
                    "SELECT 1 FROM maintenance WHERE key='camera_detection_summaries_v1'"
                ).fetchone()
                is None
            ):
                logger.info("Building saved camera detection summaries (one-time migration)")
                for row in db.execute(
                    "SELECT j.result,j.created_at FROM jobs j "
                    "JOIN camera_analyses a ON a.job_id=j.id "
                    "WHERE j.status='completed' AND j.kind IN ('image','compare')"
                ):
                    try:
                        result = Analysis.model_validate_json(row["result"])
                        self._index_camera_detections(db, result, row["created_at"])
                    except (ValidationError, ValueError, TypeError):
                        logger.warning("Skipping malformed legacy camera summary")
                        continue
                db.execute(
                    "INSERT OR REPLACE INTO maintenance "
                    "VALUES ('camera_detection_summaries_v1','1')"
                )
        object_search.migrate(self)

    def search_objects(self, **filters):
        return object_search.search(self, ACTIVITY_LABELS, **filters)

    def object_labels(self):
        return object_search.labels(self, ACTIVITY_LABELS)

    def video_analysis_enabled(self, default: bool) -> bool:
        with self.connection() as db:
            row = db.execute(
                "SELECT analyze_videos FROM application_settings WHERE id=1"
            ).fetchone()
        return bool(row["analyze_videos"]) if row is not None else default

    def runtime_settings(self) -> dict:
        with self.connection() as db:
            return {
                row[0]: json.loads(row[1]) for row in db.execute("SELECT * FROM runtime_settings")
            }

    def save_runtime_settings(self, values: dict):
        with self.connection() as db:
            db.executemany(
                "INSERT OR REPLACE INTO runtime_settings VALUES (?,?)",
                [(key, json.dumps(value)) for key, value in values.items()],
            )
            if "analyze_videos" in values:
                db.execute(
                    "INSERT INTO application_settings VALUES (1,?) "
                    "ON CONFLICT(id) DO UPDATE SET analyze_videos=excluded.analyze_videos",
                    (int(values["analyze_videos"]),),
                )

    def camera_profiles(self) -> dict:
        with self.connection() as db:
            return {
                row[0]: json.loads(row[1]) for row in db.execute("SELECT * FROM camera_profiles")
            }

    def watcher_file(self, root: Path, path: Path):
        with self.connection() as db:
            row = db.execute(
                "SELECT stamp,state FROM watcher_files WHERE root=? AND path=?",
                (str(root), str(path)),
            ).fetchone()
            return dict(row) if row else None

    def recover_watcher_files(self, root: Path):
        with self.connection() as db:
            db.execute(
                "UPDATE watcher_files SET state='deferred' WHERE root=? AND state='pending'",
                (str(root),),
            )

    def record_watcher_file(self, root: Path, path: Path, stamp, state: str):
        with self.connection() as db:
            db.execute(
                "INSERT OR REPLACE INTO watcher_files VALUES (?,?,?,?)",
                (str(root), str(path), json.dumps(stamp), state),
            )

    def deferred_sources(self, root: Path, limit: int) -> list[Path]:
        with self.connection() as db:
            return [
                Path(row[0])
                for row in db.execute(
                    "SELECT path FROM watcher_files WHERE root=? AND state='deferred' "
                    "ORDER BY rowid LIMIT ?",
                    (str(root), limit),
                )
            ]

    def deferred_count(self, root: Path) -> int:
        with self.connection() as db:
            return db.execute(
                "SELECT count(*) FROM watcher_files WHERE root=? AND state='deferred'", (str(root),)
            ).fetchone()[0]

    def remove_deferred_source(self, root: Path, path: Path):
        with self.connection() as db:
            db.execute(
                "DELETE FROM watcher_files WHERE root=? AND path=? AND state='deferred'",
                (str(root), str(path)),
            )

    def set_camera_profile(self, camera: str, values: dict):
        profile = {**self.camera_profiles().get(camera, {}), **values}
        with self.connection() as db:
            db.execute(
                "INSERT OR REPLACE INTO camera_profiles VALUES (?,?)", (camera, json.dumps(profile))
            )

    def camera_health(self) -> dict:
        with self.connection() as db:
            return {
                row["camera_id"]: dict(row) for row in db.execute("SELECT * FROM camera_health")
            }

    def record_camera_health(self, camera: str, *, received=False, analyzed=False, error=None):
        with self.connection() as db:
            db.execute("INSERT OR IGNORE INTO camera_health(camera_id) VALUES (?)", (camera,))
            if received:
                timestamp = received if isinstance(received, str) else datetime.now(UTC).isoformat()
                db.execute(
                    "UPDATE camera_health SET received_at=max(coalesce(received_at,?),?) "
                    "WHERE camera_id=?",
                    (timestamp, timestamp, camera),
                )
            if analyzed:
                db.execute(
                    "UPDATE camera_health SET analyzed_at="
                    "strftime('%Y-%m-%dT%H:%M:%fZ','now'),error=NULL WHERE camera_id=?",
                    (camera,),
                )
            if error is not None:
                db.execute("UPDATE camera_health SET error=? WHERE camera_id=?", (error, camera))

    def set_video_analysis_enabled(self, enabled: bool):
        with self.connection() as db:
            db.execute(
                "INSERT INTO application_settings VALUES (1,?) "
                "ON CONFLICT(id) DO UPDATE SET analyze_videos=excluded.analyze_videos",
                (int(enabled),),
            )

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.database, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def recover(self):
        with self.connection() as db:
            db.execute(
                "UPDATE jobs SET status='failed', stage='failed', "
                "error='Application stopped before processing finished; select the file to retry' "
                "WHERE status IN ('queued','running')"
            )
            db.execute(
                "UPDATE jobs SET status='cancelled',stage='cancelled' WHERE status='cancelling'"
            )

    @staticmethod
    def decode(row):
        if row is None:
            return None
        data = dict(row)
        data["result"] = json.loads(data["result"]) if data["result"] else None
        return data

    def get(self, job_id: str):
        with self.connection() as db:
            return self.decode(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())

    def recent(self, limit: int = 50):
        with self.connection() as db:
            return [
                self.decode(row)
                for row in db.execute(
                    "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
                )
            ]

    def recent_summaries(self, limit: int = 50) -> list[JobSummary]:
        with self.connection() as db:
            return [
                JobSummary(**dict(row))
                for row in db.execute(
                    "SELECT id,kind,source,reference,status,progress,stage,error,created_at "
                    "FROM jobs ORDER BY created_at DESC,id DESC LIMIT ?",
                    (limit,),
                )
            ]

    def analysed_cameras(self) -> set[str]:
        with self.connection() as db:
            return {
                row[0]
                for row in db.execute(
                    "SELECT DISTINCT a.camera_id FROM camera_analyses a "
                    "JOIN jobs j ON j.id=a.job_id"
                )
            }

    def has_camera(self, camera: str) -> bool:
        with self.connection() as db:
            return (
                db.execute(
                    "SELECT 1 WHERE EXISTS(SELECT 1 FROM camera_registry WHERE camera_id=?) "
                    "OR EXISTS(SELECT 1 FROM camera_names WHERE camera_id=?) "
                    "OR EXISTS(SELECT 1 FROM camera_videos WHERE camera_id=?) "
                    "OR EXISTS(SELECT 1 FROM camera_analyses a JOIN jobs j ON j.id=a.job_id "
                    "WHERE a.camera_id=?)",
                    (camera,) * 4,
                ).fetchone()
                is not None
            )

    def camera_history(
        self,
        camera: str,
        limit: int = 20,
        cursor: str | None = None,
        start: str | None = None,
        end: str | None = None,
        category: ActivityCategory = "all",
        status: str | None = None,
        changes_only: bool = False,
    ) -> CameraAnalysisPage:
        values = [camera]
        before = ""
        filters = ""
        for boundary, operator in ((start, ">="), (end, "<=")):
            if boundary:
                filters += f" AND substr(a.captured_at,1,8){operator}?"
                values.append(boundary.replace("-", ""))
        if status:
            filters += " AND j.status=?"
            values.append(status)
        if changes_only:
            filters += (
                " AND EXISTS(SELECT 1 FROM changes c WHERE c.job_id=j.id "
                "AND c.kind IN ('appeared','disappeared','moved'))"
            )
        labels = ACTIVITY_LABELS[category]
        if labels:
            filters += (
                " AND EXISTS(SELECT 1 FROM detections d WHERE d.job_id=j.id "
                f"AND d.label IN ({','.join('?' for _ in labels)}))"
            )
            values.extend(labels)
        if cursor is not None:
            try:
                position = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
            except (ValueError, binascii.Error) as exc:
                raise ValueError("invalid camera history cursor") from exc
            if (
                not isinstance(position, list)
                or len(position) != 3
                or not all(isinstance(value, str) and value for value in position)
            ):
                raise ValueError("invalid camera history cursor")
            before = "AND (a.captured_at,j.created_at,j.id)<(?,?,?)"
            values.extend(position)
        with self.connection() as db:
            rows = db.execute(
                f"""
                SELECT j.id,j.kind,j.source,j.status,j.progress,j.stage,j.error,
                    j.created_at,a.captured_at,a.timezone,a.capture_time_source,
                    coalesce(json_array_length(j.result,'$.investigation.snapshots'),0)
                        AS snapshots,
                    CASE WHEN j.status='completed' AND
                        (j.kind='video' OR json_type(j.result,'$.investigation.video')='object')
                        THEN 1 ELSE 0 END AS has_video,
                    CASE WHEN j.status='completed' THEN
                        (SELECT key FROM json_each(json_extract(j.result,'$.artifacts'))
                         WHERE value LIKE '%.jpg' LIMIT 1) ELSE NULL END AS artifact
                FROM camera_analyses a JOIN jobs j ON j.id=a.job_id
                WHERE a.camera_id=? {filters} {before}
                ORDER BY a.captured_at DESC,j.created_at DESC,j.id DESC LIMIT ?
                """,
                [*values, limit + 1],
            ).fetchall()
        items = [
            CameraAnalysis(**dict(row), folder=PurePosixPath(row["source"]).parent.as_posix())
            for row in rows[:limit]
        ]
        next_cursor = None
        if len(rows) > limit:
            last = items[-1]
            next_cursor = base64.urlsafe_b64encode(
                json.dumps([last.captured_at, last.created_at, last.id]).encode()
            ).decode()
        return CameraAnalysisPage(items=items, next_cursor=next_cursor)

    def camera_detections(self, category: ActivityCategory = "all") -> list[CameraDetection]:
        events = []
        with self.connection() as db:
            for camera in db.execute("SELECT camera_id FROM camera_registry").fetchall():
                row = db.execute(
                    "SELECT s.*,a.timezone,a.capture_time_source "
                    "FROM camera_detection_summaries s "
                    "LEFT JOIN camera_analyses a ON a.job_id=s.job_id "
                    "WHERE s.camera_id=? AND s.category=? "
                    "ORDER BY s.captured_at DESC,s.created_at DESC,s.job_id DESC LIMIT 1",
                    (camera[0], category),
                ).fetchone()
                if row is not None:
                    events.append(
                        CameraDetection(
                            **{
                                key: row[key]
                                for key in (
                                    "job_id",
                                    "camera_id",
                                    "source",
                                    "captured_at",
                                    "created_at",
                                    "artifact",
                                )
                            },
                            folder=PurePosixPath(row["source"]).parent.as_posix(),
                            detections=[
                                ObjectCount(**item) for item in json.loads(row["detections"])
                            ],
                            timezone=row["timezone"] or "UTC",
                            capture_time_source=row["capture_time_source"] or "camera_clock",
                        )
                    )
        return sorted(
            events,
            key=lambda event: (event.captured_at, event.created_at, event.job_id),
            reverse=True,
        )

    @staticmethod
    def _index_camera_detections(db: sqlite3.Connection, result: Analysis, created_at: str):
        db.execute("DELETE FROM camera_detection_summaries WHERE job_id=?", (result.id,))
        source = PurePosixPath(result.source)
        indexed = db.execute(
            "SELECT camera_id,captured_at FROM camera_analyses WHERE job_id=?", (result.id,)
        ).fetchone()
        camera = indexed["camera_id"] if indexed else mask_camera(source)
        if (
            result.kind not in ("image", "compare")
            or camera is None
            or source.suffix.lower() not in IMAGE_EXTENSIONS
        ):
            return
        snapshots = (
            [
                (snapshot.source, snapshot.detections, f"lookback-{index}")
                for index, snapshot in enumerate(result.investigation.snapshots)
            ]
            if result.investigation and result.investigation.snapshots
            else [(result.source, result.detections, "annotated")]
        )
        latest: dict[ActivityCategory, tuple[str, str, str, list[ObjectCount]]] = {}
        for path_string, detections, artifact in snapshots:
            path = PurePosixPath(path_string)
            if (
                (mask_camera(path) is not None and mask_camera(path) != camera)
                or path.parent != source.parent
                or path.suffix.lower() not in IMAGE_EXTENSIONS
            ):
                continue
            captured_at = camera_capture(path)[1] or (indexed["captured_at"] if indexed else None)
            if captured_at is None:
                raise ValueError(f"missing camera capture timestamp: {path}")
            counts = Counter(detection.label for detection in detections)
            for category, labels in ACTIVITY_LABELS.items():
                matching = [
                    ObjectCount(label=label, count=count)
                    for label, count in sorted(counts.items())
                    if not labels or label in labels
                ]
                if matching and (
                    category not in latest or (captured_at, path_string) > latest[category][:2]
                ):
                    latest[category] = (captured_at, path_string, artifact, matching)
        db.executemany(
            "INSERT INTO camera_detection_summaries VALUES (?,?,?,?,?,?,?,?)",
            [
                (
                    result.id,
                    category,
                    camera,
                    captured_at,
                    created_at,
                    path,
                    artifact,
                    json.dumps([item.model_dump() for item in detections]),
                )
                for category, (captured_at, path, artifact, detections) in latest.items()
            ],
        )

    def camera_activity(self, category: ActivityCategory = "all") -> list[CameraActivity]:
        labels = ACTIVITY_LABELS[category]
        label_filter = f"AND c.label IN ({','.join('?' for _ in labels)})" if labels else ""
        with self.connection() as db:
            rows = db.execute(
                f"""
                SELECT j.id,
                    coalesce(json_extract(c.data,'$.source'),j.source) AS source,
                    coalesce(json_extract(c.data,'$.reference'),j.reference) AS reference,
                    coalesce(json_extract(c.data,'$.artifact'),'annotated') AS artifact,
                    j.created_at,c.kind,c.label,count(*) AS count
                FROM jobs j JOIN changes c ON c.job_id=j.id
                WHERE j.status='completed' AND j.kind IN ('image','compare')
                    AND c.kind IN ('moved','appeared','disappeared')
                    AND j.source NOT LIKE 'gmail/%' AND j.reference NOT LIKE 'gmail/%'
                    {label_filter}
                GROUP BY j.id,
                    coalesce(json_extract(c.data,'$.source'),j.source),
                    coalesce(json_extract(c.data,'$.reference'),j.reference),
                    coalesce(json_extract(c.data,'$.artifact'),'annotated'),c.kind,c.label
                ORDER BY j.created_at DESC,j.id DESC,c.kind,c.label
                """,
                labels,
            ).fetchall()
        latest: dict[tuple[str, str], CameraActivity] = {}
        for row in rows:
            source = PurePosixPath(row["source"])
            reference = PurePosixPath(row["reference"])
            camera, captured_at = camera_capture(source)
            reference_camera, reference_time = camera_capture(reference)
            if (
                camera is None
                or captured_at is None
                or reference_time is None
                or camera != reference_camera
                or source.parent != reference.parent
                or captured_at <= reference_time
            ):
                continue
            folder = source.parent.as_posix()
            key = (folder, camera)
            previous = latest.get(key)
            rank = (captured_at, row["created_at"], row["id"])
            if previous is None or rank > (
                previous.captured_at,
                previous.created_at,
                previous.job_id,
            ):
                latest[key] = CameraActivity(
                    job_id=row["id"],
                    camera_id=camera,
                    folder=folder,
                    source=row["source"],
                    captured_at=captured_at,
                    created_at=row["created_at"],
                    changes=[],
                    artifact=row["artifact"],
                )
            event = latest[key]
            if event.job_id == row["id"] and event.source == row["source"]:
                event.changes.append(
                    ActivityChange(kind=row["kind"], label=row["label"], count=row["count"])
                )
        return sorted(
            latest.values(),
            key=lambda event: (event.captured_at, event.created_at, event.job_id),
            reverse=True,
        )

    def cameras(self) -> dict[str, str]:
        with self.connection() as db:
            return dict(db.execute("SELECT camera_id,source FROM camera_registry").fetchall())

    def expired_jobs(self, cutoff: str) -> list[dict]:
        with self.connection() as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT id,source FROM jobs WHERE created_at<? "
                    "AND status IN ('completed','failed','cancelled') "
                    "AND source NOT LIKE 'gmail/%'",
                    (cutoff,),
                )
            ]

    def delete_job(self, identity: str):
        with self.connection() as db:
            object_search.remove(db, identity)
            db.execute("DELETE FROM object_capture_metadata WHERE job_id=?", (identity,))
            db.execute("DELETE FROM object_missing_metadata WHERE job_id=?", (identity,))
            for table in ("detections", "changes", "camera_analyses", "camera_detection_summaries"):
                db.execute(f"DELETE FROM {table} WHERE job_id=?", (identity,))
            db.execute("DELETE FROM jobs WHERE id=?", (identity,))

    def prune_snapshot_detections(self, cutoff: str) -> int:
        with self.connection() as db:
            return db.execute(
                "DELETE FROM snapshot_detections WHERE created_at<?", (cutoff,)
            ).rowcount

    def retention_status(self) -> dict:
        with self.connection() as db:
            values = dict(db.execute("SELECT key,value FROM maintenance").fetchall())
        return {
            "last_day": values.get("retention_day"),
            "error": values.get("retention_error"),
        }

    def record_retention(self, day: str):
        with self.connection() as db:
            db.execute(
                "INSERT INTO maintenance VALUES ('retention_day',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (day,),
            )
            db.execute("DELETE FROM maintenance WHERE key='retention_error'")

    def record_retention_error(self, error: str):
        with self.connection() as db:
            db.execute(
                "INSERT INTO maintenance VALUES ('retention_error',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (error,),
            )

    def camera_names(self) -> dict[str, str]:
        with self.connection() as db:
            return dict(db.execute("SELECT camera_id,name FROM camera_names").fetchall())

    def video_cameras(self) -> set[str]:
        with self.connection() as db:
            return {row[0] for row in db.execute("SELECT camera_id FROM camera_videos")}

    def set_camera_video_enabled(self, camera: str, enabled: bool):
        with self.connection() as db:
            if enabled:
                db.execute("INSERT OR IGNORE INTO camera_videos VALUES (?)", (camera,))
            else:
                db.execute("DELETE FROM camera_videos WHERE camera_id=?", (camera,))

    def set_camera_name(self, camera: str, name: str | None):
        with self.connection() as db:
            if name is None:
                db.execute("DELETE FROM camera_names WHERE camera_id=?", (camera,))
            else:
                db.execute(
                    "INSERT INTO camera_names VALUES (?,?) "
                    "ON CONFLICT(camera_id) DO UPDATE SET name=excluded.name",
                    (camera, name),
                )

    def snapshot_detections(self, fingerprint: str) -> list[Detection] | None:
        with self.connection() as db:
            row = db.execute(
                "SELECT detections FROM snapshot_detections WHERE fingerprint=?", (fingerprint,)
            ).fetchone()
        return [Detection.model_validate(item) for item in json.loads(row[0])] if row else None

    def save_snapshot_detections(self, fingerprint: str, detections: list[Detection]):
        with self.connection() as db:
            db.execute(
                "INSERT OR REPLACE INTO snapshot_detections(fingerprint,detections,created_at) "
                "VALUES (?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))",
                (fingerprint, json.dumps([d.model_dump() for d in detections])),
            )

    def cached(self, fingerprint: str):
        with self.connection() as db:
            rows = db.execute(
                "SELECT * FROM jobs WHERE fingerprint=? "
                "AND status IN ('queued','running','completed') "
                "ORDER BY created_at DESC",
                (fingerprint,),
            ).fetchall()
        for row in rows:
            job = self.decode(row)
            if job["status"] != "completed":
                return job
            if all(
                (self.output / job["id"] / name).is_file()
                for name in job["result"]["artifacts"].values()
            ):
                return job
        return None

    def create(
        self,
        job_id: str,
        fingerprint: str,
        kind: str,
        source: str,
        reference: str | None,
        camera: str | None = None,
        captured_at: str | None = None,
        timezone: str = "UTC",
        capture_time_source: str | None = None,
    ):
        with self.connection() as db:
            db.execute(
                "INSERT INTO jobs (id,fingerprint,kind,source,reference,status) "
                "VALUES (?,?,?,?,?,?)",
                (job_id, fingerprint, kind, source, reference, "queued"),
            )
            path = PurePosixPath(source)
            camera = camera or mask_camera(path)
            db.execute(
                "INSERT INTO object_capture_metadata VALUES (?,?,?,?,?)",
                (
                    job_id,
                    camera,
                    captured_at or camera_capture(path)[1],
                    timezone,
                    capture_time_source
                    or ("camera_clock" if camera_capture(path)[0] else "file_mtime"),
                ),
            )
            if kind in ("image", "compare", "video") and camera is not None:
                db.execute(
                    "INSERT INTO camera_analyses"
                    "(job_id,camera_id,captured_at,timezone,capture_time_source) "
                    "VALUES (?,?,?,?,?)",
                    (
                        job_id,
                        camera,
                        captured_at or camera_capture(path)[1],
                        timezone,
                        capture_time_source
                        or ("camera_clock" if camera_capture(path)[0] else "file_mtime"),
                    ),
                )
            if kind in ("image", "compare") and camera is not None:
                db.execute(
                    "INSERT INTO camera_registry VALUES (?,?) "
                    "ON CONFLICT(camera_id) DO UPDATE SET source=excluded.source",
                    (camera, source),
                )

    def progress(self, job_id: str, value: float, stage: str):
        with self.connection() as db:
            db.execute(
                "UPDATE jobs SET status='running', progress=?, stage=? WHERE id=? "
                "AND status NOT IN ('cancelling','cancelled')",
                (min(0.99, max(0, value)), stage, job_id),
            )

    def cancelled(self, job_id: str, error: str = "Cancelled by user", running=False):
        status = "cancelling" if running else "cancelled"
        with self.connection() as db:
            db.execute(
                "UPDATE jobs SET status=?,stage=?,error=? WHERE id=?",
                (status, status, error, job_id),
            )

    def fail(self, job_id: str, error: str):
        with self.connection() as db:
            db.execute(
                "UPDATE jobs SET status='failed', stage='failed', error=? WHERE id=?",
                (error, job_id),
            )
            db.execute("DELETE FROM camera_detection_summaries WHERE job_id=?", (job_id,))

    def finish(self, result: Analysis):
        with self.connection() as db:
            row = db.execute("SELECT created_at FROM jobs WHERE id=?", (result.id,)).fetchone()
            if row is None:
                raise ValueError(f"job not found: {result.id}")
            db.execute(
                "UPDATE jobs SET status='completed', progress=1, stage='completed', result=? "
                "WHERE id=?",
                (result.model_dump_json(), result.id),
            )
            self._index_camera_detections(db, result, row["created_at"])
            object_search.index(
                db,
                {
                    "id": result.id,
                    "kind": result.kind,
                    "source": result.source,
                    "result": result.model_dump_json(),
                    "created_at": row["created_at"],
                },
            )
            db.executemany(
                "INSERT INTO detections VALUES (?,?,?,?,?)",
                [
                    (result.id, d.label, d.confidence, json.dumps(d.bbox), d.track_id)
                    for d in result.detections
                ],
            )
            if result.investigation is not None:
                db.executemany(
                    "INSERT INTO changes VALUES (?,?,?,?)",
                    [
                        (
                            result.id,
                            change.kind,
                            change.label,
                            json.dumps(
                                {
                                    **change.model_dump(),
                                    "source": step.source,
                                    "reference": step.reference,
                                    "artifact": step.artifact,
                                }
                            ),
                        )
                        for step in result.investigation.steps
                        for change in step.comparison.changes
                    ],
                )
            elif result.comparison:
                db.executemany(
                    "INSERT INTO changes VALUES (?,?,?,?)",
                    [
                        (result.id, c.kind, c.label, c.model_dump_json())
                        for c in result.comparison.changes
                    ],
                )
