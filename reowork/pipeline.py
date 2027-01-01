import hashlib
import json
import logging
import threading
import time
import uuid
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import cv2

from reowork.compare import compare
from reowork.config import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, Settings
from reowork.detector import Detector, YoloDetector
from reowork.detector import device_info as resolve_device_info
from reowork.ffmpeg import find_ffmpeg, probe_encoder, resolve_video_encoder
from reowork.files import camera_capture, relative_path, workspace_path
from reowork.investigation import LOOKBACK_SECONDS, capture_time, investigation_paths
from reowork.masks import Mask, MaskStore, filter_detections, mask_camera
from reowork.models import Analysis, Investigation, Snapshot, SnapshotComparison
from reowork.report import save_report, save_snapshot_annotation
from reowork.retention import clean_old_files
from reowork.snapshot_video import VIDEO_POLICY, build_snapshot_video
from reowork.store import Store
from reowork.tracker import JobCancelledError, track_video

logger = logging.getLogger(__name__)
Kind = Literal["image", "compare", "video"]


class QueueFullError(RuntimeError):
    pass


def signature(path: Path) -> tuple[str, int, int]:
    info = path.stat()
    return str(path), info.st_size, info.st_mtime_ns


def read_image(path: Path):
    image = cv2.imread(str(path))
    if image is None:
        raise ValueError(f"cannot decode image: {path.name}")
    return image


class AnalysisService:
    def __init__(self, settings: Settings, detector: Detector | None = None):
        self.settings = settings
        self.store = Store(settings.output)
        self.masks = MaskStore(settings.output)
        saved = self.store.runtime_settings()
        if saved:
            validated = Settings.model_validate({**settings.model_dump(), **saved})
            for key in saved:
                setattr(settings, key, getattr(validated, key))
        settings.analyze_videos = self.store.video_analysis_enabled(settings.analyze_videos)
        self.store.recover()
        self.detector = detector if detector is not None else YoloDetector(settings)
        # One worker owns the model, including mutable video tracker state.
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="analysis")
        self.lock = threading.RLock()
        self.futures: dict[str, Future] = {}
        self.job_inputs: dict[str, list[Path]] = {}
        self.cancel_events: dict[str, threading.Event] = {}
        self.accepting = True
        self.last_received_at: str | None = None
        self.last_analyzed_at: str | None = None
        self.last_error: str | None = None
        self.watcher = None
        self.encoder_lock = threading.Lock()
        self.encoder_cache: tuple | None = None
        health = self.store.camera_health().values()
        self.last_received_at = max(
            (row["received_at"] for row in health if row["received_at"]), default=None
        )
        health = self.store.camera_health().values()
        self.last_analyzed_at = max(
            (row["analyzed_at"] for row in health if row["analyzed_at"]), default=None
        )

    def close(self):
        self.quiesce()
        self.executor.shutdown(wait=True)

    def quiesce(self):
        with self.lock:
            self.accepting = False
            for identity in list(self.futures):
                self.cancel(identity)
        # Do not hold the service lock while waiting for its worker.
        with self.lock:
            futures = list(self.futures.values())
        for future in futures:
            try:
                future.result()
            except CancelledError:
                pass

    def queue_info(self) -> dict:
        with self.lock:
            active = [f for f in self.futures.values() if not f.done()]
            return {
                "queued": sum(not f.running() for f in active),
                "running": sum(f.running() for f in active),
                "capacity": self.settings.queue_capacity,
            }

    def source_camera(self, path: Path) -> str | None:
        relative = relative_path(self.settings, path)
        native = mask_camera(Path(relative))
        if native:
            return native
        profiles = self.store.camera_profiles()
        matches = [
            (len(profile["source_folder"]), camera)
            for camera, profile in profiles.items()
            if profile.get("source_folder") is not None
            and (
                relative == profile["source_folder"]
                or relative.startswith(profile["source_folder"].rstrip("/") + "/")
                or profile["source_folder"] in {"", "."}
            )
        ]
        return max(matches)[1] if matches else None

    def received(self, path: Path):
        received = (
            datetime.fromtimestamp(path.stat().st_mtime, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
        self.last_received_at = max(self.last_received_at or received, received)
        camera = self.source_camera(path)
        if camera:
            self.store.record_camera_health(camera, received=received)

    def profile_options(self, path: Path) -> dict:
        return self.effective_profile(self.source_camera(path))

    def effective_profile(self, camera: str | None) -> dict:
        profile = self.store.camera_profiles().get(camera, {})
        preset = profile.get("profile", "balanced")
        sizes = {"fast": 640, "balanced": self.settings.inference_size, "quality": 1920}
        return {
            "confidence": profile.get("confidence", self.settings.confidence),
            "inference_size": profile.get("inference_size", sizes[preset]),
            "categories": profile.get("categories", ["all"]),
            "tile_size": profile.get("tile_size", 0),
            "timezone": profile.get("timezone", "UTC"),
        }

    def device_info(self) -> dict:
        if hasattr(self.detector, "device_info"):
            return self.detector.device_info()
        return resolve_device_info(self.settings.device)

    def encoder_health(self) -> dict:
        preference = self.settings.video_encoder
        try:
            executable = find_ffmpeg()
            key = (preference, executable, signature(Path(executable)))
            error = None
        except (OSError, RuntimeError) as exc:
            executable, error = None, str(exc)
            key = (preference, error)
        with self.encoder_lock:
            now = time.monotonic()
            if (
                self.encoder_cache
                and self.encoder_cache[0] == key
                and now - self.encoder_cache[1] < 60
            ):
                return dict(self.encoder_cache[2])
            result = {"configured": preference, "available": False}
            if error:
                result["error"] = error
            else:
                try:
                    active = "libx264"
                    if preference in {"auto", "nvenc"}:
                        try:
                            probe_encoder(executable, "h264_nvenc")
                            active = "h264_nvenc"
                        except RuntimeError:
                            if preference == "nvenc":
                                raise
                    if active == "libx264":
                        probe_encoder(executable, active)
                    result.update(active=active, available=True)
                except RuntimeError as exc:
                    result["error"] = str(exc)
            self.encoder_cache = (key, time.monotonic(), result)
            return dict(result)

    def queue_depth(self) -> int:
        with self.lock:
            return sum(1 for future in self.futures.values() if not future.done())

    def cancel(self, identity: str) -> dict | None:
        with self.lock:
            job = self.store.get(identity)
            if job is None:
                return None
            if job["status"] in {"completed", "failed", "cancelled"}:
                return job
            event = self.cancel_events.get(identity)
            if event is not None:
                event.set()
            future = self.futures.get(identity)
            if future is not None and future.cancel():
                self.store.cancelled(identity)
                self.futures.pop(identity, None)
                self.job_inputs.pop(identity, None)
                self.cancel_events.pop(identity, None)
            else:
                self.store.cancelled(identity, running=True)
            return self.store.get(identity)

    def set_video_analysis_enabled(self, enabled: bool):
        with self.lock:
            self.store.set_video_analysis_enabled(enabled)
            self.settings.analyze_videos = enabled
        logger.info("Video analysis %s", "enabled" if enabled else "disabled")

    def set_camera_video_enabled(self, camera: str, enabled: bool):
        with self.lock:
            self.store.set_camera_video_enabled(camera, enabled)
        logger.info(
            "Snapshot videos for camera %s %s", camera, "enabled" if enabled else "disabled"
        )

    def _image_masks(self, kind: Kind, path: Path, ref: Path | None) -> dict[str, Mask | None]:
        if kind == "video":
            return {}
        cameras = {
            camera
            for image in (path, ref)
            if image is not None and (camera := self.source_camera(image)) is not None
        }
        with self.masks.lock:
            return {camera: self.masks.get(camera) for camera in sorted(cameras)}

    def submit(self, kind: Kind, source: str | Path, reference: str | Path | None = None) -> dict:
        with self.lock:
            return self._submit(kind, source, reference)

    def _submit(self, kind: Kind, source: str | Path, reference: str | Path | None) -> dict:
        if not self.accepting:
            raise QueueFullError("Source is restarting; retry shortly")
        path = workspace_path(self.settings, source)
        ref = workspace_path(self.settings, reference) if reference is not None else None
        allowed = VIDEO_EXTENSIONS if kind == "video" else IMAGE_EXTENSIONS
        if path.suffix.lower() not in allowed:
            raise ValueError(f"{kind} requires {'a video' if kind == 'video' else 'an image'}")
        if kind == "compare":
            if ref is None or ref.suffix.lower() not in IMAGE_EXTENSIONS:
                raise ValueError("comparison requires two images")
        elif ref is not None:
            raise ValueError("reference is only supported for comparison")
        snapshots = investigation_paths(self.settings, path) if kind == "image" else None
        if snapshots is not None and len(snapshots) > 1:
            ref = snapshots[-2]
        inputs = snapshots if snapshots is not None else [path] + ([ref] if ref else [])
        stamps = [signature(image) for image in inputs]
        profiles = {str(image): self.profile_options(image) for image in inputs}
        options = self.settings.model_dump(
            mode="json",
            exclude={
                "gmail",
                "analyze_videos",
                "retention_enabled",
                "listen_host",
                "allowed_hosts",
            },
        )
        profile = self.profile_options(path)
        options.update(profile)
        for key in (
            "setup_complete",
            "watch_enabled",
            "source_retention_enabled",
            "retention_days",
            "source_retention_days",
            "queue_capacity",
            "recent_image_priority",
            "watcher_max_pending",
            "watcher_max_retries",
        ):
            options.pop(key, None)
        model_file = Path(self.settings.model)
        model_stamp = signature(model_file) if model_file.is_file() else self.settings.model
        masks = self._image_masks(kind, path, ref)
        digests = {camera: mask.digest if mask else None for camera, mask in masks.items()}
        camera = self.source_camera(path)
        timezone = profile["timezone"]
        provenance = "camera_clock" if camera_capture(path)[0] else "file_mtime"
        fingerprint = [
            kind,
            stamps,
            options,
            model_stamp,
            profiles,
            ["camera", camera, timezone, provenance],
        ]
        if snapshots is not None:
            fingerprint.append(["investigation-v1", LOOKBACK_SECONDS])
        if any(digests.values()):
            fingerprint.append(digests)
        if kind == "video" and not self.settings.analyze_videos:
            raise ValueError("Video analysis is disabled in application settings")
        build_video = (
            snapshots is not None
            and len(snapshots) > 1
            and mask_camera(Path(relative_path(self.settings, path))) in self.store.video_cameras()
        )
        if build_video:
            fingerprint.append(VIDEO_POLICY)
        key = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()
        cached = self.store.cached(key)
        if cached is not None:
            return cached
        if self.queue_depth() >= self.settings.queue_capacity:
            raise QueueFullError("Analysis queue is full; retry after a job finishes")
        self.received(path)
        identity = uuid.uuid4().hex
        self.store.create(
            identity,
            key,
            kind,
            relative_path(self.settings, path),
            relative_path(self.settings, ref) if ref else None,
            camera,
            camera_capture(path)[1]
            or datetime.fromtimestamp(path.stat().st_mtime, ZoneInfo(timezone)).strftime(
                "%Y%m%d%H%M%S"
            ),
            timezone,
            provenance,
        )
        self.futures = {k: v for k, v in self.futures.items() if not v.done()}
        self.job_inputs = {k: v for k, v in self.job_inputs.items() if k in self.futures}
        self.cancel_events = {k: v for k, v in self.cancel_events.items() if k in self.futures}
        cancel_event = threading.Event()
        self.job_inputs[identity] = inputs
        self.cancel_events[identity] = cancel_event
        self.futures[identity] = self.executor.submit(
            self._run,
            identity,
            kind,
            path,
            ref,
            stamps,
            digests,
            snapshots,
            [options, model_stamp, profiles],
            build_video,
            cancel_event,
        )
        return self.store.get(identity)

    def cleanup(self, now: datetime | None = None) -> dict[str, int]:
        with self.lock:
            future = self.executor.submit(self._cleanup, now)
        return future.result()

    def _cleanup(self, now: datetime | None) -> dict[str, int]:
        with self.lock:
            active = {identity for identity, future in self.futures.items() if not future.done()}
            protected = {path for identity in active for path in self.job_inputs[identity]}
            if self.watcher is not None:
                with self.watcher.lock:
                    protected.update(self.watcher.pending)
                    protected.update(path for path, _ in self.watcher.previous.values())
            return clean_old_files(self.settings, self.store, protected, active, now)

    def wait(self, identity: str) -> dict:
        with self.lock:
            future = self.futures.get(identity)
        if future:
            try:
                future.result()
            except CancelledError:
                pass
        job = self.store.get(identity)
        if job["status"] in {"failed", "cancelled", "cancelling"}:
            raise RuntimeError(job["error"])
        return job

    def _detect_cached(
        self,
        path: Path,
        stamp,
        frame,
        mask: Mask | None,
        detection_options: list,
        cancel_event: threading.Event | None = None,
    ):
        options = {**detection_options[0], **detection_options[2].get(str(path), {})}
        cache_options = {key: value for key, value in options.items() if key != "timezone"}
        key = hashlib.sha256(
            json.dumps(
                [
                    "snapshot-v1",
                    stamp,
                    [cache_options, detection_options[1]],
                    mask.digest if mask else None,
                ],
                sort_keys=True,
            ).encode()
        ).hexdigest()
        detections = self.store.snapshot_detections(key)
        if detections is None:
            if isinstance(self.detector, YoloDetector):
                self.detector.inference_options = {
                    "conf": options["confidence"],
                    "imgsz": options["inference_size"],
                }
            detections = filter_detections(
                self._detect_frame(frame, options, cancel_event),
                mask,
                (frame.shape[1], frame.shape[0]),
            )
            if signature(path) != stamp:
                raise ValueError(f"image changed during processing: {path.name}")
            self.store.save_snapshot_detections(key, detections)
        return key, detections

    def _detect_frame(self, frame, options: dict, cancel_event=None):
        from reowork.store import ACTIVITY_LABELS

        size = options.get("tile_size", 0)
        height, width = frame.shape[:2]
        if size and ((height + size - 1) // size) * ((width + size - 1) // size) > 64:
            raise ValueError("tiled inference is limited to 64 tiles per image")
        detections = []
        step = max(1, int(size * 0.8)) if size else max(height, width)
        if size and ((height + step - 1) // step) * ((width + step - 1) // step) > 64:
            raise ValueError("tiled inference is limited to 64 tiles per image")
        for y in range(0, height, step):
            for x in range(0, width, step):
                if cancel_event is not None and cancel_event.is_set():
                    raise JobCancelledError("Cancelled by user")
                crop = frame[y : y + size, x : x + size] if size else frame
                for detection in self.detector.detect(crop):
                    left, top, right, bottom = detection.bbox
                    candidate = detection.model_copy(
                        update={"bbox": (left + x, top + y, right + x, bottom + y)}
                    )
                    detections.append(candidate)
        if size:
            selected = []
            for detection in sorted(detections, key=lambda d: d.confidence, reverse=True):
                if not any(self._overlap(detection, old) for old in selected):
                    selected.append(detection)
            detections = selected
        categories = options.get("categories", ["all"])
        labels = {label for category in categories for label in ACTIVITY_LABELS[category]}
        return [
            d
            for d in detections
            if d.confidence >= options["confidence"] and ("all" in categories or d.label in labels)
        ]

    @staticmethod
    def _overlap(a, b):
        if a.label != b.label:
            return False
        x1, y1, x2, y2 = a.bbox
        u1, v1, u2, v2 = b.bbox
        intersection = max(0, min(x2, u2) - max(x1, u1)) * max(0, min(y2, v2) - max(y1, v1))
        union = (x2 - x1) * (y2 - y1) + (u2 - u1) * (v2 - v1) - intersection
        return union > 0 and intersection / union > 0.5

    def _run(
        self,
        identity: str,
        kind: Kind,
        path: Path,
        ref: Path | None,
        stamps: list,
        digests: dict,
        snapshots: list[Path] | None,
        detection_options: list,
        build_video: bool,
        cancel_event: threading.Event | None = None,
    ):
        try:
            if cancel_event is not None and cancel_event.is_set():
                raise JobCancelledError("Cancelled by user")
            if isinstance(self.detector, YoloDetector):
                options = detection_options[0]
                self.detector.inference_options = {
                    "conf": options["confidence"],
                    "imgsz": options["inference_size"],
                }
            with self.lock:
                if kind == "video" and not self.settings.analyze_videos:
                    raise ValueError("Video analysis is disabled in application settings")
                if snapshots is not None and len(snapshots) > 1:
                    enabled = (
                        mask_camera(Path(relative_path(self.settings, path)))
                        in self.store.video_cameras()
                    )
                    if enabled != build_video:
                        raise ValueError(
                            "camera video setting changed while queued; select the file again"
                        )
            # Re-resolve at execution time: files may wait in the queue.
            path = workspace_path(self.settings, path)
            ref = workspace_path(self.settings, ref) if ref else None
            inputs = (
                [workspace_path(self.settings, image) for image in snapshots]
                if snapshots is not None
                else [path] + ([ref] if ref else [])
            )
            current_stamps = [signature(image) for image in inputs]
            if current_stamps != stamps:
                raise ValueError(
                    "file changed while queued; select it again after upload completes"
                )
            masks = self._image_masks(kind, path, ref)
            if {camera: mask.digest if mask else None for camera, mask in masks.items()} != digests:
                raise ValueError("camera mask changed while queued; select the file again")
            directory = self.settings.output / identity
            directory.mkdir()
            self.store.progress(identity, 0.01, "Loading model and media")
            result = Analysis(
                id=identity,
                kind=kind,
                source=relative_path(self.settings, path),
                reference=relative_path(self.settings, ref) if ref else None,
                masks={camera: mask.digest for camera, mask in masks.items() if mask},
            )
            frame = None
            if snapshots is not None:
                frame = self._investigate(
                    result, inputs, stamps, masks, detection_options, directory, cancel_event
                )
                if build_video:
                    if cancel_event is not None and cancel_event.is_set():
                        raise JobCancelledError("Cancelled by user")
                    self.store.progress(identity, 0.96, "Building snapshot video")
                    result.investigation.video = build_snapshot_video(
                        directory, len(inputs), frame.shape[1], frame.shape[0]
                    )
                    result.artifacts["window-video"] = "window.mp4"
            elif kind == "video":
                encoder = resolve_video_encoder(self.settings.video_encoder, find_ffmpeg())
                tracks, count, fps = track_video(
                    path,
                    directory / "annotated.mp4",
                    self.detector,
                    lambda value, stage: self.store.progress(identity, value, stage),
                    encoder=encoder,
                    cancel=cancel_event,
                )
                from reowork.store import ACTIVITY_LABELS

                categories = detection_options[0].get("categories", ["all"])
                labels = {label for category in categories for label in ACTIVITY_LABELS[category]}
                if "all" not in categories:
                    tracks = [track for track in tracks if track.label in labels]
                result.tracks, result.frame_count, result.fps = tracks, count, fps
                result.artifacts["annotated"] = "annotated.mp4"
            else:
                frame = read_image(path)
                _, result.detections = self._detect_cached(
                    path,
                    stamps[0],
                    frame,
                    masks.get(self.source_camera(path)),
                    detection_options,
                    cancel_event,
                )
                if cancel_event is not None and cancel_event.is_set():
                    raise JobCancelledError("Cancelled by user")
                self.store.progress(identity, 0.6, "Analyzing objects")
                if ref is not None:
                    before = read_image(ref)
                    _, ref_detections = self._detect_cached(
                        ref,
                        stamps[1],
                        before,
                        masks.get(self.source_camera(ref)),
                        detection_options,
                        cancel_event,
                    )
                    if cancel_event is not None and cancel_event.is_set():
                        raise JobCancelledError("Cancelled by user")
                    result.comparison = compare(
                        before,
                        frame,
                        ref_detections,
                        result.detections,
                        self.settings,
                    )
            final_stamps = [signature(image) for image in inputs]
            if final_stamps != stamps:
                raise ValueError(
                    "file changed during processing; select it again after upload completes"
                )
            if cancel_event is not None and cancel_event.is_set():
                raise JobCancelledError("Cancelled by user")
            save_report(directory, result, frame)
            with self.lock:
                if cancel_event is not None and cancel_event.is_set():
                    raise JobCancelledError("Cancelled by user")
                self.store.finish(result)
                self.last_analyzed_at = datetime.now(UTC).isoformat()
                self.last_error = None
                camera = self.source_camera(path)
                if camera:
                    self.store.record_camera_health(camera, analyzed=True)
        except JobCancelledError as exc:
            logger.info("Analysis %s cancelled", identity)
            self.store.cancelled(identity, str(exc))
        except Exception as exc:
            # Background failures must remain visible through the API and the SQLite history.
            logger.exception("Analysis %s failed", identity)
            self.store.fail(identity, f"{type(exc).__name__}: {exc}")
            self.last_error = f"{type(exc).__name__}: {exc}"
            camera = self.source_camera(path)
            if camera:
                self.store.record_camera_health(camera, error=self.last_error)
        finally:
            with self.lock:
                self.futures.pop(identity, None)
                self.job_inputs.pop(identity, None)
                self.cancel_events.pop(identity, None)

    def _investigate(
        self,
        result: Analysis,
        paths: list[Path],
        stamps: list,
        masks: dict[str, Mask | None],
        detection_options: list,
        directory: Path,
        cancel_event: threading.Event | None = None,
    ):
        captured = capture_time(paths[-1])
        investigation = Investigation(
            window_seconds=LOOKBACK_SECONDS,
            window_start=(captured - timedelta(seconds=LOOKBACK_SECONDS)).strftime("%Y%m%d%H%M%S"),
            captured_at=captured.strftime("%Y%m%d%H%M%S"),
        )
        result.investigation = investigation
        previous_frame = None
        previous_detections = []
        previous_key = None
        frame = None
        for index, (path, stamp) in enumerate(zip(paths, stamps, strict=True)):
            if cancel_event is not None and cancel_event.is_set():
                raise JobCancelledError("Cancelled by user")
            source = relative_path(self.settings, path)
            mask = masks.get(self.source_camera(path))
            frame = read_image(path)
            key, detections = self._detect_cached(
                path, stamp, frame, mask, detection_options, cancel_event
            )
            if cancel_event is not None and cancel_event.is_set():
                raise JobCancelledError("Cancelled by user")
            investigation.snapshots.append(
                Snapshot(
                    source=source,
                    captured_at=capture_time(path).strftime("%Y%m%d%H%M%S"),
                    detections=detections,
                )
            )
            result.detections = detections
            comparison = None
            if previous_frame is not None:
                comparison = compare(
                    previous_frame, frame, previous_detections, detections, self.settings
                )
                step = SnapshotComparison(
                    source=source,
                    reference=investigation.snapshots[-2].source,
                    captured_at=investigation.snapshots[-1].captured_at,
                    comparison=comparison,
                    artifact=f"lookback-{index}",
                )
                investigation.steps.append(step)
                result.comparison = comparison
            artifact = f"lookback-{index}"
            step_result = Analysis(
                id=result.id,
                kind="image",
                source=source,
                detections=detections,
                comparison=comparison,
            )
            annotation_key = hashlib.sha256(json.dumps([key, previous_key]).encode()).hexdigest()
            save_snapshot_annotation(
                directory, f"{artifact}.jpg", annotation_key, frame, step_result
            )
            result.artifacts[artifact] = f"{artifact}.jpg"
            previous_frame, previous_detections = frame, detections
            previous_key = key
            self.store.progress(
                result.id,
                0.02 + (index + 1) / len(paths) * 0.92,
                f"Investigating snapshot {index + 1} / {len(paths)} "
                f"(past {LOOKBACK_SECONDS // 60} minutes)",
            )
        return frame
