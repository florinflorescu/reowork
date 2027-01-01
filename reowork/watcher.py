import json
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from heapq import heappop, heappush
from pathlib import Path

from watchdog.events import FileSystemEventHandler
from watchdog.observers.polling import PollingObserver

from reowork.config import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, Settings
from reowork.files import camera_capture, workspace_path
from reowork.investigation import LOOKBACK_SECONDS, capture_time
from reowork.pipeline import AnalysisService, QueueFullError, signature

logger = logging.getLogger(__name__)
STARTUP_PICTURES = 5


@dataclass
class Pending:
    stamp: tuple[str, int, int]
    since: float
    retries: int = 0
    retry_at: float = 0


class DirectoryWatcher(FileSystemEventHandler):
    def __init__(self, settings: Settings, service: AnalysisService):
        self.settings = settings
        self.service = service
        self.service.store.recover_watcher_files(settings.workspace)
        self.pending: dict[Path, Pending] = {}
        self.previous: dict[tuple[Path, str | None], tuple[Path, tuple[str, int, int]]] = {}
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.observer = PollingObserver(timeout=0.5)
        self.thread = threading.Thread(target=self._loop, name="folder-watcher")
        self.error: str | None = None
        self.error_path: Path | None = None

    def start(self):
        self.settings.workspace.mkdir(parents=True, exist_ok=True)
        self.observer.schedule(self, str(self.settings.workspace), recursive=True)
        self.observer.start()
        try:
            self.promote_deferred()
            self.scan_recent()
            self.thread.start()
        except (OSError, RuntimeError, ValueError):
            self.observer.stop()
            self.observer.join()
            raise

    def scan_recent(self):
        cutoff = time.time() - self.settings.source_retention_days * 24 * 3600
        groups: dict[tuple[Path, str], list[tuple[datetime, str, Path]]] = {}
        for candidate in self.settings.workspace.rglob("*"):
            if candidate.suffix.lower() not in IMAGE_EXTENSIONS:
                continue
            camera = self.service.source_camera(candidate)
            if camera is None:
                continue
            try:
                path = workspace_path(self.settings, candidate)
                if path != candidate.absolute():
                    logger.warning("Skipping startup camera-image alias: %s", candidate)
                    continue
                if path.relative_to(self.settings.workspace).parts[0].lower() == "gmail":
                    continue
                if path == self.settings.reference_image:
                    continue
                if self.settings.source_retention_enabled and path.stat().st_mtime < cutoff:
                    continue
                captured = (
                    capture_time(path)
                    if camera_capture(path)[0]
                    else datetime.fromtimestamp(path.stat().st_mtime)
                )
            except (ValueError, OSError) as exc:
                logger.warning(
                    "Skipping unavailable or invalid startup picture %s: %s", candidate, exc
                )
                continue
            recent = groups.setdefault((path.parent, camera), [])
            heappush(recent, (captured, path.name, path))
            if len(recent) > STARTUP_PICTURES:
                heappop(recent)
        queued = 0
        for recent in groups.values():
            for _, _, path in sorted(recent):
                self.notice(path)
                with self.lock:
                    queued += path in self.pending
        logger.info(
            "Startup scan queued %s recent NVR pictures across %s camera views (up to %s each)",
            queued,
            len(groups),
            STARTUP_PICTURES,
        )

    def stop(self):
        self.stopped.set()
        if self.observer.is_alive():
            self.observer.stop()
            self.observer.join()
        if self.thread.is_alive():
            self.thread.join()

    def on_created(self, event):
        self._event(event.src_path, event.is_directory)

    def on_modified(self, event):
        if not event.is_directory:
            self._event(event.src_path, False)

    def on_moved(self, event):
        self._event(event.dest_path, event.is_directory)

    def _event(self, value, is_directory: bool):
        path = Path(value)
        if is_directory:
            for child in path.rglob("*"):
                if child.is_file():
                    self.notice(child)
        else:
            self.notice(path)

    def notice(self, path: Path):
        try:
            path = workspace_path(self.settings, path)
            stamp = signature(path)
        except (ValueError, OSError) as exc:
            self.error = str(exc)
            return
        if path == self.settings.reference_image:
            return
        if path.suffix.lower() in VIDEO_EXTENSIONS and not self.settings.analyze_videos:
            logger.debug("Skipping video upload %s: video analysis is disabled", path)
            return
        if self.settings.gmail.enabled and path.is_relative_to(
            self.settings.gmail_directory.resolve()
        ):
            return
        saved = self.service.store.watcher_file(self.settings.workspace, path)
        if (
            saved
            and saved["state"] == "processed"
            and json.loads(saved["stamp"]) == self.processed_stamp(path, stamp)
        ):
            return
        with self.lock:
            old = self.pending.get(path)
            if old is None or old.stamp != stamp:
                self.service.received(path)
                if old is None and len(self.pending) >= self.settings.watcher_max_pending:
                    self.service.store.record_watcher_file(
                        self.settings.workspace, path, stamp, "deferred"
                    )
                    self.error = (
                        "Watcher pending limit reached; remaining uploads are deferred "
                        "and will automatically resume as capacity becomes available"
                    )
                    logger.warning(self.error)
                    return
                self.pending[path] = Pending(stamp, time.monotonic())
                self.service.store.record_watcher_file(
                    self.settings.workspace, path, stamp, "pending"
                )

    def processed_stamp(self, path: Path, stamp) -> list:
        camera = self.service.source_camera(path)
        mask = self.service.masks.get(camera) if camera else None
        model = Path(self.settings.model)
        options = self.settings.model_dump(
            mode="json",
            exclude={
                "gmail",
                "setup_complete",
                "watch_enabled",
                "analyze_videos",
                "retention_enabled",
                "source_retention_enabled",
                "retention_days",
                "source_retention_days",
                "queue_capacity",
                "watcher_max_pending",
                "watcher_max_retries",
                "recent_image_priority",
                "listen_host",
                "allowed_hosts",
            },
        )
        return [
            list(stamp),
            options,
            self.service.profile_options(path),
            list(signature(model)) if model.is_file() else self.settings.model,
            mask.digest if mask else None,
            camera in self.service.store.video_cameras(),
        ]

    def promote_deferred(self):
        with self.lock:
            available = self.settings.watcher_max_pending - len(self.pending)
        if available <= 0:
            return
        for path in self.service.store.deferred_sources(self.settings.workspace, available):
            try:
                workspace_path(self.settings, path)
            except (OSError, ValueError):
                self.service.store.remove_deferred_source(self.settings.workspace, path)
                continue
            self.notice(path)
        if (
            self.error
            and self.error_path is None
            and self.service.store.deferred_count(self.settings.workspace) == 0
        ):
            self.error = None

    def drain(self, now: float | None = None):
        now = time.monotonic() if now is None else now

        def capture_order(item: tuple[Path, Pending]):
            path, pending = item
            camera, captured_at = camera_capture(path)
            return str(path.parent), camera or "", captured_at or f"{pending.stamp[2]:020d}"

        with self.lock:
            if self.settings.recent_image_priority:
                candidates = sorted(
                    self.pending.items(),
                    key=lambda item: (
                        item[0].suffix.lower() in VIDEO_EXTENSIONS,
                        -item[1].stamp[2],
                        str(item[0]),
                    ),
                )
            else:
                candidates = sorted(self.pending.items(), key=capture_order)
        for path, item in candidates:
            if self.stopped.is_set():
                break
            if now < item.retry_at:
                continue
            try:
                stamp = signature(workspace_path(self.settings, path))
                if stamp != item.stamp:
                    self.notice(path)
                    continue
                if stamp[1] == 0 or now - item.since < self.settings.stable_seconds:
                    continue
                processed = self.processed_stamp(path, stamp)
                self._process(path)
                self.service.store.record_watcher_file(
                    self.settings.workspace, path, processed, "processed"
                )
                if self.error_path == path:
                    self.error = None
                    self.error_path = None
            except (ValueError, OSError, RuntimeError) as exc:
                self.error = f"{path.name}: {exc}"
                self.error_path = path
                self.service.last_error = self.error
                camera = self.service.source_camera(path)
                if camera:
                    self.service.store.record_camera_health(camera, error=self.error)
                logger.exception("Could not analyze uploaded file %s", path)
                if isinstance(exc, QueueFullError) or (
                    not isinstance(exc, ValueError)
                    and item.retries < self.settings.watcher_max_retries
                ):
                    item.retries += 1
                    item.retry_at = now + min(60, 2 ** min(item.retries, 6))
                    continue
                self.service.store.record_watcher_file(
                    self.settings.workspace, path, item.stamp, "failed"
                )
            with self.lock:
                if self.pending.get(path) == item:
                    self.pending.pop(path, None)
        self.promote_deferred()

    def _process(self, path: Path):
        _, captured_at = camera_capture(path)
        camera = self.service.source_camera(path)
        camera_key = (path.parent, camera)
        if path.suffix.lower() in VIDEO_EXTENSIONS:
            if not self.settings.analyze_videos:
                logger.info("Skipping video upload %s: video analysis is disabled", path)
                return
            job = self.service.submit("video", path)
        elif path.suffix.lower() in IMAGE_EXTENSIONS:
            if camera_capture(path)[0] is not None and self.settings.reference_mode == "previous":
                job = self.service.submit("image", path)
                self.service.wait(job["id"])
                logger.info(
                    "Investigated %s [camera=%s, capture=%s, lookback=%ss]: %s",
                    path,
                    camera,
                    captured_at,
                    LOOKBACK_SECONDS,
                    job["id"],
                )
                return
            reference = self.settings.reference_image
            if self.settings.reference_mode == "previous":
                prior = self.previous.get(camera_key)
                reference = None
                if prior is not None:
                    previous_path, previous_stamp = prior
                    if previous_path.is_file() and signature(previous_path) == previous_stamp:
                        reference = previous_path
                    else:
                        logger.warning(
                            "Previous image changed or was removed; starting a new baseline"
                        )
            job = self.service.submit("compare" if reference else "image", path, reference)
        else:
            return
        self.service.wait(job["id"])
        if path.suffix.lower() in IMAGE_EXTENSIONS:
            self.previous[camera_key] = (path, signature(path))
        if camera is not None:
            logger.info(
                "Analyzed %s [camera=%s, capture=%s]: %s",
                path,
                camera,
                captured_at,
                job["id"],
            )
        else:
            logger.info("Analyzed %s: %s", path, job["id"])

    def _loop(self):
        while not self.stopped.wait(0.25):
            self.drain()
