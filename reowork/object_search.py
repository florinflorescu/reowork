"""Durable, inference-free indexing of retained per-source observations."""

import base64
import binascii
import hashlib
import json
import math
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path, PurePosixPath
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from reowork.files import camera_capture
from reowork.models import ObjectSearchPage

COCO_LABELS = (
    "person,bicycle,car,motorcycle,airplane,bus,train,truck,boat,traffic light,fire hydrant,"
    "stop sign,parking meter,bench,bird,cat,dog,horse,sheep,cow,elephant,bear,zebra,giraffe,"
    "backpack,umbrella,handbag,tie,suitcase,frisbee,skis,snowboard,sports ball,kite,baseball bat,"
    "baseball glove,skateboard,surfboard,tennis racket,bottle,wine glass,cup,fork,knife,spoon,"
    "bowl,banana,apple,sandwich,orange,broccoli,carrot,hot dog,pizza,donut,cake,chair,couch,"
    "potted plant,bed,dining table,toilet,tv,laptop,mouse,remote,keyboard,cell phone,microwave,"
    "oven,toaster,sink,refrigerator,book,clock,vase,scissors,teddy bear,hair drier,toothbrush"
).split(",")

SCHEMA = """
CREATE TABLE IF NOT EXISTS object_observations (
    job_id TEXT NOT NULL, ordinal INTEGER NOT NULL, source TEXT NOT NULL,
    camera_key TEXT NOT NULL, camera_id TEXT, kind TEXT NOT NULL,
    captured_at TEXT, capture_date TEXT, timezone TEXT, capture_time_source TEXT,
    created_at TEXT NOT NULL, artifact TEXT, artifact_file TEXT, issue TEXT,
    PRIMARY KEY(job_id,ordinal)
);
CREATE INDEX IF NOT EXISTS object_identity
    ON object_observations(camera_key,source,created_at DESC,job_id DESC,ordinal DESC);
CREATE INDEX IF NOT EXISTS object_dates
    ON object_observations(capture_date,captured_at DESC,job_id DESC,ordinal DESC);
CREATE INDEX IF NOT EXISTS object_camera_dates
    ON object_observations(camera_id,capture_date);
CREATE INDEX IF NOT EXISTS object_timezones
    ON object_observations(timezone,capture_date);
CREATE TABLE IF NOT EXISTS object_labels (
    job_id TEXT NOT NULL, ordinal INTEGER NOT NULL, label TEXT NOT NULL, count INTEGER NOT NULL,
    PRIMARY KEY(job_id,ordinal,label)
);
CREATE INDEX IF NOT EXISTS object_label_lookup ON object_labels(label,job_id,ordinal);
CREATE TABLE IF NOT EXISTS object_offsets (
    job_id TEXT NOT NULL, ordinal INTEGER NOT NULL, position INTEGER NOT NULL,
    label TEXT NOT NULL, start_seconds REAL, end_seconds REAL, track_id INTEGER,
    PRIMARY KEY(job_id,ordinal,position)
);
CREATE TABLE IF NOT EXISTS object_index_jobs (
    job_id TEXT PRIMARY KEY, issue TEXT
);
CREATE TABLE IF NOT EXISTS object_capture_metadata (
    job_id TEXT PRIMARY KEY, camera_id TEXT, captured_at TEXT,
    timezone TEXT, capture_time_source TEXT
);
CREATE TABLE IF NOT EXISTS object_missing_metadata (
    job_id TEXT PRIMARY KEY
);
"""


def remove(db, job_id):
    for table in ("object_observations", "object_labels", "object_offsets", "object_index_jobs"):
        db.execute(f"DELETE FROM {table} WHERE job_id=?", (job_id,))


def valid_number(value):
    try:
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value >= 0
        )
    except OverflowError:
        return False


def index(db, row):
    """Parse one saved report at a time; incomplete sources still suppress older positives."""
    remove(db, row["id"])
    try:
        report = json.loads(row["result"])
    except (ValueError, TypeError, RecursionError):
        report = None
    job_issue = None
    if not isinstance(report, dict):
        # Retain an unsearchable observation so a newer corrupt report cannot expose
        # stale positives from a previous analysis of the same source.
        report = {"source": row["source"]}
        job_issue = "Malformed report"
    saved = (
        db.execute("SELECT * FROM object_capture_metadata WHERE job_id=?", (row["id"],)).fetchone()
        or db.execute("SELECT * FROM camera_analyses WHERE job_id=?", (row["id"],)).fetchone()
    )
    if db.execute("SELECT 1 FROM object_missing_metadata WHERE job_id=?", (row["id"],)).fetchone():
        if saved:
            saved = {**dict(saved), "timezone": None, "capture_time_source": None}
    investigation = report.get("investigation")
    snapshots = investigation.get("snapshots") if isinstance(investigation, dict) else None
    observations = (
        snapshots
        if isinstance(snapshots, list) and snapshots and row["kind"] != "video"
        else [report]
    )
    artifacts = report.get("artifacts")
    artifacts = artifacts if isinstance(artifacts, dict) else {}
    primary_source = str(PurePosixPath(row["source"].replace("\\", "/")))
    for ordinal, observation in enumerate(observations):
        if not isinstance(observation, dict):
            job_issue = "Malformed snapshot"
            continue
        source = observation.get("source", row["source"])
        if not isinstance(source, str) or not source:
            job_issue = "Missing source"
            continue
        source = str(PurePosixPath(source.replace("\\", "/")))
        camera = saved["camera_id"] if saved else None
        # Camera mapping and timezone belong to the saved analysis, not today's registry.
        _, filename_time = camera_capture(PurePosixPath(source))
        captured = observation.get("captured_at") if observations is snapshots else None
        captured = captured or (
            saved["captured_at"] if saved and source == primary_source else None
        )
        captured = captured or filename_time
        timezone = saved["timezone"] if saved else None
        provenance = saved["capture_time_source"] if saved else None
        issue = None
        try:
            if not isinstance(captured, str) or len(captured) != 14 or not captured.isdigit():
                raise ValueError
            local = datetime.strptime(captured, "%Y%m%d%H%M%S")
            zone = ZoneInfo(timezone) if timezone else None
            if zone is None or not provenance:
                raise ValueError
            # Nonexistent spring-forward wall times cannot represent a capture.
            if not any(
                local.replace(tzinfo=zone, fold=fold)
                .astimezone(UTC)
                .astimezone(zone)
                .replace(tzinfo=None)
                == local
                for fold in (0, 1)
            ):
                raise ValueError
            capture_date = local.date().isoformat()
        except (ValueError, TypeError, ZoneInfoNotFoundError):
            issue = "Missing or invalid saved capture time, timezone or provenance"
            capture_date = None
        artifact = f"lookback-{ordinal}" if observations is snapshots else "annotated"
        artifact_file = artifacts.get(artifact)
        if not isinstance(artifact_file, str):
            artifact_file = None
            artifact = None
        values = observation.get("tracks" if row["kind"] == "video" else "detections")
        if not isinstance(values, list):
            issue = "Missing or malformed saved detection/track metadata"
            capture_date = None
            values = []
        db.execute(
            "INSERT INTO object_observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                row["id"],
                ordinal,
                source,
                camera or "",
                camera,
                "video" if row["kind"] == "video" else "image",
                captured,
                capture_date,
                timezone,
                provenance,
                row["created_at"],
                artifact,
                artifact_file,
                issue,
            ),
        )
        counts = Counter(
            value["label"]
            for value in values
            if isinstance(value, dict) and isinstance(value.get("label"), str) and value["label"]
        )
        db.executemany(
            "INSERT INTO object_labels VALUES (?,?,?,?)",
            [(row["id"], ordinal, label, count) for label, count in sorted(counts.items())],
        )
        if row["kind"] == "video":
            fps = report.get("fps")
            for position, value in enumerate(values):
                if (
                    not isinstance(value, dict)
                    or not isinstance(value.get("label"), str)
                    or value["label"] not in counts
                ):
                    continue
                first, last = value.get("first_frame"), value.get("last_frame")
                available = (
                    valid_number(fps)
                    and fps > 0
                    and valid_number(first)
                    and valid_number(last)
                    and last >= first
                )
                start_seconds, end_seconds = (
                    (first / fps, last / fps) if available else (None, None)
                )
                if not (valid_number(start_seconds) and valid_number(end_seconds)):
                    start_seconds = end_seconds = None
                track = value.get("track_id")
                db.execute(
                    "INSERT INTO object_offsets VALUES (?,?,?,?,?,?,?)",
                    (
                        row["id"],
                        ordinal,
                        position,
                        value["label"],
                        start_seconds,
                        end_seconds,
                        track
                        if isinstance(track, int)
                        and not isinstance(track, bool)
                        and -(2**63) <= track < 2**63
                        else None,
                    ),
                )
    db.execute("INSERT INTO object_index_jobs VALUES (?,?)", (row["id"], job_issue))


def migrate(store):
    with store.connection() as db:
        existing = {
            row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        db.executescript(SCHEMA)
        if (
            not {"object_observations", "object_labels", "object_offsets", "object_index_jobs"}
            <= existing
        ):
            db.execute("DELETE FROM maintenance WHERE key='object_search_v1'")
            db.execute("DELETE FROM object_index_jobs")
        if db.execute("SELECT 1 FROM maintenance WHERE key='object_search_v1'").fetchone():
            return
    # Commit bounded batches; restarting resumes by the per-job marker.
    while True:
        with store.connection() as db:
            rows = db.execute(
                "SELECT j.id,j.source,j.kind,j.created_at FROM jobs j "
                "WHERE j.status='completed' AND j.kind IN ('image','compare','video') "
                "AND NOT EXISTS (SELECT 1 FROM object_index_jobs i WHERE i.job_id=j.id) "
                "ORDER BY j.id LIMIT 64"
            ).fetchall()
            if not rows:
                db.execute("INSERT OR REPLACE INTO maintenance VALUES ('object_search_v1','1')")
                return
            for row in rows:
                saved_result = db.execute(
                    "SELECT result FROM jobs WHERE id=?", (row["id"],)
                ).fetchone()[0]
                index(db, {**dict(row), "result": saved_result})


def artifact_path(output: Path, job_id: str, filename: str | None) -> Path | None:
    if (
        not isinstance(filename, str)
        or not filename
        or not job_id
        or "/" in job_id
        or "\\" in job_id
        or job_id in {".", ".."}
    ):
        return None
    try:
        root = output.resolve()
        directory = (root / job_id).resolve()
        candidate = (directory / filename).resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    if directory != root / job_id or not directory.is_relative_to(root):
        return None
    if candidate == directory or not candidate.is_relative_to(directory):
        return None
    return candidate


def labels(store, groups):
    with store.connection() as db:
        saved = [
            row[0]
            for row in db.execute(
                "SELECT DISTINCT l.label FROM object_labels l "
                "JOIN jobs j ON j.id=l.job_id WHERE j.status='completed'"
            )
        ]
    return {
        "labels": sorted(set(COCO_LABELS) | set(saved)),
        "groups": [{"value": value, "label": value.title()} for value in groups],
    }


def search(
    store,
    groups,
    *,
    label=None,
    category="all",
    camera=None,
    start=None,
    end=None,
    limit=30,
    cursor=None,
    now=None,
):
    if not 1 <= limit <= 100 or category not in groups:
        raise ValueError("Invalid search limit or category")
    if label is not None and (not label or len(label) > 100):
        raise ValueError("Invalid object label")
    if label is not None and category != "all":
        raise ValueError("Choose either label or category")
    for boundary in (start, end):
        if boundary is not None:
            try:
                if date.fromisoformat(boundary).isoformat() != boundary:
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise ValueError("Dates must use YYYY-MM-DD") from exc
    if start and end and start > end:
        raise ValueError("start must be on or before end")
    filters = [label, category, camera, start, end, limit]
    digest = hashlib.sha256(json.dumps(filters).encode()).hexdigest()
    key = None
    anchor = (now or datetime.now(UTC)).astimezone(UTC)
    if cursor:
        try:
            if len(cursor) > 2048:
                raise ValueError
            payload = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
            if payload["v"] != 1 or payload["filter"] != digest:
                raise ValueError
            key = payload["key"]
            if (
                not isinstance(key, list)
                or len(key) != 4
                or not all(isinstance(value, str) for value in key[:3])
                or not isinstance(key[3], int)
                or isinstance(key[3], bool)
                or key[3] < 0
            ):
                raise ValueError
            anchor = datetime.fromisoformat(payload["now"])
            if anchor.tzinfo is None or not 2 <= anchor.year <= 9998:
                raise ValueError
            datetime.strptime(key[0], "%Y%m%d%H%M%S")
            datetime.fromisoformat(key[1])
            if len(key[0]) != 14 or not key[2]:
                raise ValueError
        except (ValueError, TypeError, KeyError, binascii.Error) as exc:
            raise ValueError("Invalid cursor or cursor does not match search filters") from exc
    matching = (label,) if label else groups[category]
    parameters = []
    conditions = ["o.capture_date IS NOT NULL"]
    if camera is not None:
        conditions.append("o.camera_id=?")
        parameters.append(camera)
    with store.connection() as db:
        zones = [
            row[0]
            for row in db.execute(
                "SELECT DISTINCT timezone FROM object_observations WHERE capture_date IS NOT NULL"
            )
        ]
        windows = []
        for timezone in zones:
            today = anchor.astimezone(ZoneInfo(timezone)).date()
            windows.append("(o.timezone=? AND o.capture_date>=? AND o.capture_date<=?)")
            parameters.extend(
                [
                    timezone,
                    start or ("0001-01-01" if end else (today - timedelta(days=2)).isoformat()),
                    end or ("9999-12-31" if start else today.isoformat()),
                ]
            )
        conditions.append("(" + " OR ".join(windows) + ")" if windows else "0")
        conditions.append(
            "EXISTS(SELECT 1 FROM object_labels l WHERE l.job_id=o.job_id "
            "AND l.ordinal=o.ordinal"
            + (f" AND l.label IN ({','.join('?' for _ in matching)})" if matching else "")
            + ")"
        )
        parameters.extend(matching)
        if key:
            conditions.append("(o.captured_at,o.created_at,o.job_id,o.ordinal)<(?,?,?,?)")
            parameters.extend(key)
        latest = """
            FROM object_observations o JOIN jobs j ON j.id=o.job_id
            WHERE j.status='completed' AND NOT EXISTS (
                SELECT 1 FROM object_observations n JOIN jobs nj ON nj.id=n.job_id
                WHERE n.camera_key=o.camera_key AND n.source=o.source
                AND nj.status='completed'
                AND (n.created_at,n.job_id,n.ordinal)>(o.created_at,o.job_id,o.ordinal)
            )
        """
        rows = db.execute(
            "SELECT o.* "
            + latest
            + " AND "
            + " AND ".join(conditions)
            + " ORDER BY o.captured_at DESC,o.created_at DESC,o.job_id DESC,o.ordinal DESC LIMIT ?",
            [*parameters, limit + 1],
        ).fetchall()
        coverage = db.execute(
            "SELECT COUNT(*) AS total,COUNT(o.capture_date) AS searchable "
            + latest
            + (" AND o.camera_id=?" if camera is not None else ""),
            (camera,) if camera is not None else (),
        ).fetchone()
        malformed = db.execute(
            "SELECT COUNT(*) FROM object_index_jobs i JOIN jobs j ON j.id=i.job_id "
            "WHERE j.status='completed' AND i.issue IS NOT NULL"
            " AND NOT EXISTS(SELECT 1 FROM object_observations o WHERE o.job_id=i.job_id)"
            + (
                " AND EXISTS(SELECT 1 FROM camera_analyses a "
                "WHERE a.job_id=i.job_id AND a.camera_id=?)"
                if camera is not None
                else ""
            ),
            (camera,) if camera is not None else (),
        ).fetchone()[0]
        selected = rows[:limit]
        items = []
        # One bounded query each for page labels/offsets, never full report JSON.
        page_conditions = " OR ".join("(job_id=? AND ordinal=?)" for _ in selected) or "0"
        page_args = [value for row in selected for value in (row["job_id"], row["ordinal"])]
        counts = {}
        offsets = {}
        for value in db.execute(
            f"SELECT * FROM object_labels WHERE {page_conditions} ORDER BY label", page_args
        ):
            if not matching or value["label"] in matching:
                counts.setdefault((value["job_id"], value["ordinal"]), []).append(
                    {"label": value["label"], "count": value["count"]}
                )
        for value in db.execute(
            f"SELECT * FROM object_offsets WHERE {page_conditions} ORDER BY position", page_args
        ):
            if not matching or value["label"] in matching:
                offsets.setdefault((value["job_id"], value["ordinal"]), []).append(
                    {
                        name: value[name]
                        for name in ("label", "start_seconds", "end_seconds", "track_id")
                    }
                )
        for row in selected:
            identity = row["job_id"], row["ordinal"]
            path = artifact_path(store.output, row["job_id"], row["artifact_file"])
            try:
                available = path is not None and path.is_file()
            except OSError:
                available = False
            items.append(
                {
                    **{
                        name: row[name]
                        for name in (
                            "job_id",
                            "source",
                            "kind",
                            "camera_id",
                            "captured_at",
                            "timezone",
                            "capture_time_source",
                            "artifact",
                        )
                    },
                    "artifact_available": available,
                    "detections": counts.get(identity, []),
                    "offsets": offsets.get(identity, []),
                }
            )
    next_cursor = None
    if len(rows) > limit:
        last = selected[-1]
        next_cursor = base64.urlsafe_b64encode(
            json.dumps(
                {
                    "v": 1,
                    "filter": digest,
                    "now": anchor.isoformat(),
                    "key": [
                        last[name] for name in ("captured_at", "created_at", "job_id", "ordinal")
                    ],
                }
            ).encode()
        ).decode()
    notes = [
        "Search covers retained completed analyses only; unprocessed, failed, disabled or "
        "category-filtered analysis and deleted results cannot be recovered.",
        "Capture times and timezones use saved metadata; file_mtime times are approximate.",
    ]
    unsearchable = coverage["total"] - coverage["searchable"] + malformed
    if unsearchable:
        notes.append("Some retained sources lack valid capture metadata or readable saved results.")
    if any(item["camera_id"] is None for item in items):
        notes.append("Some matching analyses have no saved camera assignment.")
    if any(not item["artifact_available"] for item in items):
        notes.append("Some saved artifacts are missing or unavailable; open the retained report.")
    if any(
        offset["start_seconds"] is None or offset["end_seconds"] is None
        for item in items
        for offset in item["offsets"]
    ):
        notes.append(
            "Some video tracks have no valid saved FPS or frame range; seeking is unavailable."
        )
    return ObjectSearchPage(
        items=items,
        next_cursor=next_cursor,
        coverage={
            "indexed_sources": coverage["searchable"],
            "unsearchable_sources": unsearchable,
            "notes": notes,
        },
    )
