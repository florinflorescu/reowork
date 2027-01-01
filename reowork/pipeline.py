import hashlib
import json
import logging
import threading
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

import cv2

from reowork.compare import compare
from reowork.config import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, Settings
from reowork.detector import Detector, YoloDetector
from reowork.detector import device_info as resolve_device_info
from reowork.ffmpeg import find_ffmpeg, resolve_video_encoder
from reowork.files import relative_path, workspace_path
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
        settings.analyze_videos = self.store.video_analysis_enabled(settings.analyze_videos)
        self.store.recover()
        self.detector = detector if detector is not None else YoloDetector(settings)
        # One worker owns the model, including mutable video tracker state.
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="analysis")
        self.lock = threading.RLock()
        self.futures: dict[str, Future] = {}
        self.job_inputs: dict[str, list[Path]] = {}
        self.cancel_events: dict[str, threading.Event] = {}

    def close(self):
        self.executor.shutdown(wait=True)

    def device_info(self) -> dict:
        if hasattr(self.detector, "device_info"):
            return self.detector.device_info()
        return resolve_device_info(self.settings.device)

    def queue_depth(self) -> int:
        with self.lock:
            return sum(1 for future in self.futures.values() if not future.done())

    def cancel(self, identity: str) -> dict | None:
        with self.lock:
            job = self.store.get(identity)
            if job is None:
                return None
            if job["status"] in {"completed", "failed"}:
                return job
            event = self.cancel_events.get(identity)
            if event is not None:
                event.set()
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
            if image is not None
            and (camera := mask_camera(Path(relative_path(self.settings, image)))) is not None
        }
        with self.masks.lock:
            return {camera: self.masks.get(camera) for camera in sorted(cameras)}

    def submit(self, kind: Kind, source: str | Path, reference: str | Path | None = None) -> dict:
        with self.lock:
            return self._submit(kind, source, reference)

    def _submit(self, kind: Kind, source: str | Path, reference: str | Path | None) -> dict:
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
        model_file = Path(self.settings.model)
        model_stamp = signature(model_file) if model_file.is_file() else self.settings.model
        masks = self._image_masks(kind, path, ref)
        digests = {camera: mask.digest if mask else None for camera, mask in masks.items()}
        fingerprint = [kind, stamps, options, model_stamp]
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
        identity = uuid.uuid4().hex
        self.store.create(
            identity,
            key,
            kind,
            relative_path(self.settings, path),
            relative_path(self.settings, ref) if ref else None,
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
            [options, model_stamp],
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
            return clean_old_files(self.settings, self.store, protected, active, now)

    def wait(self, identity: str) -> dict:
        with self.lock:
            future = self.futures.get(identity)
        if future:
            future.result()
        job = self.store.get(identity)
        if job["status"] == "failed":
            raise RuntimeError(job["error"])
        return job

    def _detect_cached(
        self,
        path: Path,
        stamp,
        frame,
        mask: Mask | None,
        detection_options: list,
    ):
        key = hashlib.sha256(
            json.dumps(
                ["snapshot-v1", stamp, detection_options, mask.digest if mask else None],
                sort_keys=True,
            ).encode()
        ).hexdigest()
        detections = self.store.snapshot_detections(key)
        if detections is None:
            detections = filter_detections(
                self.detector.detect(frame), mask, (frame.shape[1], frame.shape[0])
            )
            if signature(path) != stamp:
                raise ValueError(f"image changed during processing: {path.name}")
            self.store.save_snapshot_detections(key, detections)
        return key, detections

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
                result.tracks, result.frame_count, result.fps = tracks, count, fps
                result.artifacts["annotated"] = "annotated.mp4"
            else:
                frame = read_image(path)
                _, result.detections = self._detect_cached(
                    path,
                    stamps[0],
                    frame,
                    masks.get(mask_camera(Path(result.source))),
                    detection_options,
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
                        masks.get(mask_camera(Path(result.reference))),
                        detection_options,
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
        except JobCancelledError as exc:
            logger.info("Analysis %s cancelled", identity)
            self.store.fail(identity, str(exc))
        except Exception as exc:
            # Background failures must remain visible through the API and the SQLite history.
            logger.exception("Analysis %s failed", identity)
            self.store.fail(identity, f"{type(exc).__name__}: {exc}")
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
            mask = masks.get(mask_camera(Path(source)))
            frame = read_image(path)
            key, detections = self._detect_cached(path, stamp, frame, mask, detection_options)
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
