import errno
import logging
import re
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from reowork.config import IMAGE_EXTENSIONS, Settings
from reowork.store import Store

if TYPE_CHECKING:
    from reowork.pipeline import AnalysisService

logger = logging.getLogger(__name__)
RETENTION_DAYS = 2
ARTIFACT_NAME = re.compile(
    r"(?:annotated(?:\.partial)?\.(?:jpg|mp4)|result\.json(?:\.tmp)?|"
    r"window(?:\.partial)?\.mp4|lookback-\d+\.jpg)"
)


def remove_empty_parents(directory: Path, root: Path):
    while directory != root:
        try:
            directory.rmdir()
        except OSError as exc:
            if exc.errno in {errno.ENOTEMPTY, errno.EEXIST, errno.ENOENT}:
                return
            raise
        directory = directory.parent


def clean_old_files(
    settings: Settings,
    store: Store,
    protected: set[Path],
    active_jobs: set[str],
    now: datetime | None = None,
    dry_run: bool = False,
) -> dict[str, int]:
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        raise ValueError("retention cleanup requires a timezone-aware time")
    cutoff = current.astimezone(UTC) - timedelta(days=settings.retention_days)
    cutoff_stamp = cutoff.timestamp()
    cutoff_text = cutoff.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    counts = {"pictures": 0, "jobs": 0, "artifacts": 0, "cached_detections": 0}
    sample_paths = []
    workspace = settings.workspace
    output = settings.output
    if workspace in {Path(workspace.anchor), Path.home()}:
        raise ValueError("refusing retention cleanup of a filesystem root or home directory")
    if workspace.resolve() != workspace or output.resolve() != output:
        raise ValueError("retention workspace or output path changed; restart with verified paths")
    pictures = (
        [
            path
            for path in workspace.rglob("*")
            if path.suffix.lower() in IMAGE_EXTENSIONS and path.is_file()
        ]
        if settings.source_retention_enabled
        else []
    )
    for path in pictures:
        resolved = path.resolve()
        watcher_file = store.watcher_file(workspace, path)
        if (
            resolved != path.absolute()
            or resolved.is_relative_to(output)
            or resolved.is_relative_to(settings.gmail_directory)
            or resolved == settings.reference_image
            or resolved in protected
            or (watcher_file and watcher_file["state"] in {"deferred", "pending"})
        ):
            continue
        try:
            modified = path.stat().st_mtime
        except FileNotFoundError:
            logger.debug("Picture was already removed before retention cleanup: %s", path)
            continue
        if modified < (current - timedelta(days=settings.source_retention_days)).timestamp():
            sample_paths.append(str(path))
            if not dry_run:
                path.unlink()
            counts["pictures"] += 1
            if not dry_run:
                remove_empty_parents(path.parent, workspace)

    for job in store.expired_jobs(cutoff_text) if settings.retention_enabled else []:
        if job["id"] in active_jobs:
            continue
        directory = output / job["id"]
        if (
            not re.fullmatch(r"[a-f0-9]{32}", job["id"])
            or directory.is_symlink()
            or directory.resolve().parent != output
        ):
            logger.warning("Skipping unsafe expired analysis directory: %s", directory)
            continue
        if directory.is_dir():
            for artifact in directory.iterdir():
                if (
                    artifact.is_symlink()
                    or not artifact.is_file()
                    or not ARTIFACT_NAME.fullmatch(artifact.name)
                ):
                    logger.warning("Preserving unrecognized file in expired analysis: %s", artifact)
                    continue
                sample_paths.append(str(artifact))
                if not dry_run:
                    artifact.unlink()
                counts["artifacts"] += 1
            if not dry_run:
                try:
                    directory.rmdir()
                except OSError as exc:
                    if exc.errno not in {errno.ENOTEMPTY, errno.EEXIST}:
                        raise
        if not dry_run:
            store.delete_job(job["id"])
        counts["jobs"] += 1

    cache = output / "snapshots"
    if settings.retention_enabled and cache.is_dir() and not cache.is_symlink():
        for annotation in cache.iterdir():
            if (
                annotation.is_symlink()
                or not annotation.is_file()
                or not re.fullmatch(r"[a-f0-9]{64}\.jpg", annotation.name)
            ):
                continue
            stamp = annotation.stat()
            if stamp.st_nlink == 1 and stamp.st_mtime < cutoff_stamp:
                sample_paths.append(str(annotation))
                if not dry_run:
                    annotation.unlink()
                counts["artifacts"] += 1
    if settings.retention_enabled and not dry_run:
        counts["cached_detections"] = store.prune_snapshot_detections(cutoff_text)
    if dry_run:
        return {
            **counts,
            "sample_paths": sample_paths[:20],
            "source_enabled": settings.source_retention_enabled,
            "source_days": settings.source_retention_days,
            "artifact_days": settings.retention_days,
        }
    logger.info("Daily retention cleanup (older than 48 hours): %s", counts)
    return counts


class DailyCleanup:
    def __init__(self, service: "AnalysisService"):
        self.service = service
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="daily-cleanup")

    def start(self):
        self.thread.start()

    def stop(self):
        self.stopped.set()
        self.thread.join()

    def run_due(self, now: datetime | None = None) -> bool:
        settings = getattr(self.service, "settings", None)
        if settings and not (settings.retention_enabled or settings.source_retention_enabled):
            return False
        current = now or datetime.now().astimezone()
        day = current.astimezone().date().isoformat()
        last_day = self.service.store.retention_status()["last_day"]
        if last_day is not None and last_day >= day:
            return False
        self.service.cleanup(current)
        self.service.store.record_retention(day)
        return True

    def _loop(self):
        while not self.stopped.is_set():
            try:
                self.run_due()
            except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                logger.exception("Daily retention cleanup failed; will retry")
                try:
                    self.service.store.record_retention_error(str(exc))
                except sqlite3.Error:
                    logger.exception("Could not save the retention cleanup error")
            self.stopped.wait(30)
