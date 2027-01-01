import logging
import os
import threading
from contextlib import ExitStack, asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from reowork.config import IMAGE_EXTENSIONS, Settings, validate_source
from reowork.ffmpeg import check_ffmpeg
from reowork.files import relative_path, workspace_path
from reowork.gmail import GmailIntake
from reowork.masks import MAX_MASK_BYTES, validate_camera
from reowork.models import (
    ActivityCategory,
    CameraActivity,
    CameraAnalysisPage,
    CameraDetection,
    ObjectSearchPage,
)
from reowork.object_search import artifact_path
from reowork.pipeline import AnalysisService, QueueFullError
from reowork.retention import DailyCleanup, clean_old_files
from reowork.watcher import DirectoryWatcher

logger = logging.getLogger(__name__)


class ImageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str


class CompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    a: str
    b: str


class AnalysisSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    analyze_videos: StrictBool | None = None
    workspace: str | None = None
    watch_enabled: StrictBool | None = None
    retention_enabled: StrictBool | None = None
    source_retention_enabled: StrictBool | None = None
    retention_days: int | None = Field(default=None, ge=1, le=3650)
    source_retention_days: int | None = Field(default=None, ge=1, le=3650)
    setup_complete: StrictBool | None = None
    confirm_source_deletion: StrictBool = False

    @model_validator(mode="after")
    def valid_patch(self):
        if not self.model_fields_set:
            raise ValueError("provide at least one setting")
        if any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("settings must not be null")
        return self


class CameraSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, max_length=80)
    build_video: StrictBool | None = None
    source_folder: str | None = None
    timezone: str | None = None
    profile: Literal["fast", "balanced", "quality"] | None = None
    confidence: float | None = Field(default=None, gt=0, le=1)
    inference_size: int | None = Field(default=None, ge=320, le=4096)
    categories: list[ActivityCategory] | None = Field(default=None, min_length=1, max_length=4)
    tile_size: int | None = Field(default=None, ge=0, le=4096)

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value):
        if value is not None:
            try:
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise ValueError("timezone must be an IANA timezone") from exc
        return value

    @field_validator("tile_size")
    @classmethod
    def valid_tile(cls, value):
        if value is not None and 0 < value < 320:
            raise ValueError("tile_size must be 0 or at least 320")
        return value

    @model_validator(mode="after")
    def require_setting(self):
        if not self.model_fields_set:
            raise ValueError("provide a camera name or build_video setting")
        if "build_video" in self.model_fields_set and self.build_video is None:
            raise ValueError("build_video must be a boolean")
        if any(
            getattr(self, key) is None for key in self.model_fields_set - {"name", "source_folder"}
        ):
            raise ValueError("camera settings must not be null")
        return self

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError("camera name must not contain control characters")
        return value.strip() or None


def create_app(
    settings: Settings, service: AnalysisService | None = None, web_dist: Path | None = None
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.service = service if service is not None else AnalysisService(settings)
        if not settings.setup_complete:
            settings.workspace.mkdir(parents=True, exist_ok=True)
        app.state.lifecycle_lock = threading.RLock()
        with ExitStack() as resources:
            resources.callback(app.state.service.close)
            app.state.watcher = None
            app.state.gmail = None
            app.state.cleanup = None
            resources.callback(stop_components, app)
            start_components(app)
            yield

    def stop_components(app):
        # Cancel the worker before joining watcher/Gmail threads waiting for it.
        app.state.service.quiesce()
        app.state.service.watcher = None
        with ExitStack() as stopping:
            for name in ("cleanup", "gmail", "watcher"):
                component = getattr(app.state, name, None)
                if component is not None:
                    setattr(app.state, name, None)
                    stopping.callback(component.stop)

    def start_components(app):
        app.state.service.accepting = True
        for name, enabled, factory in (
            (
                "watcher",
                settings.watch_enabled,
                lambda: DirectoryWatcher(settings, app.state.service),
            ),
            ("gmail", settings.gmail.enabled, lambda: GmailIntake(settings, app.state.service)),
            (
                "cleanup",
                settings.retention_enabled or settings.source_retention_enabled,
                lambda: DailyCleanup(app.state.service),
            ),
        ):
            if enabled:
                if name == "watcher" and settings.setup_complete:
                    try:
                        validate_source(settings, settings.workspace)
                    except (ValueError, OSError) as exc:
                        app.state.service.last_error = str(exc)
                        logger.warning("Source watcher unavailable: %s", exc)
                        continue
                component = factory()
                component.start()
                setattr(app.state, name, component)
                if name == "watcher":
                    app.state.service.watcher = component

    app = FastAPI(title="ReoWork", lifespan=lifespan)
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["localhost", "127.0.0.1", "[::1]", "testserver", *settings.allowed_hosts],
    )

    @app.middleware("http")
    async def same_origin_requests(request: Request, call_next):
        origin = request.headers.get("origin")
        if origin:
            try:
                parsed = urlsplit(origin)
                same_origin = (
                    parsed.scheme in {"http", "https"}
                    and parsed.scheme == request.url.scheme
                    and parsed.hostname == request.url.hostname
                    and (parsed.port or (443 if parsed.scheme == "https" else 80))
                    == (request.url.port or (443 if request.url.scheme == "https" else 80))
                    and parsed.username is None
                    and parsed.password is None
                    and not (parsed.path or parsed.query or parsed.fragment)
                )
            except ValueError:
                same_origin = False
            if not same_origin:
                return JSONResponse(
                    {"detail": "Only same-origin browser requests are allowed"}, status_code=403
                )
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(FileNotFoundError)
    async def not_found(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(ValueError)
    async def bad_input(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(QueueFullError)
    async def queue_full(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=429, headers={"Retry-After": "2"})

    @app.get("/api/config")
    def config(request: Request):
        service = request.app.state.service
        return {
            "workspace": settings.workspace.name,
            "workspace_path": str(settings.workspace),
            "output_path": str(settings.output),
            "setup_complete": settings.setup_complete,
            "retention_enabled": settings.retention_enabled,
            "source_retention_enabled": settings.source_retention_enabled,
            "retention_days": settings.retention_days,
            "source_retention_days": settings.source_retention_days,
            "watch_enabled": settings.watch_enabled,
            "reference_mode": settings.reference_mode,
            "model": settings.model,
            "video_encoder": settings.video_encoder,
            "device": service.device_info(),
            "queue_depth": service.queue_depth(),
            "analyze_videos": settings.analyze_videos,
            "retention": {
                "enabled": settings.retention_enabled,
                "days": settings.retention_days,
                **service.store.retention_status(),
            },
        }

    @app.patch("/api/config")
    def update_config(body: AnalysisSettingsRequest, request: Request):
        app = request.app
        service = app.state.service
        values = body.model_dump(exclude_unset=True, exclude={"confirm_source_deletion"})
        if body.source_retention_enabled and not body.confirm_source_deletion:
            raise HTTPException(
                400, "Enabling source deletion requires confirm_source_deletion:true"
            )
        if "workspace" in values:
            values["workspace"] = validate_source(settings, values["workspace"])
            if (
                values["workspace"] != settings.workspace
                and body.source_retention_enabled is not True
            ):
                values["source_retention_enabled"] = False
        if body.setup_complete:
            validate_source(settings, values.get("workspace", settings.workspace))
        candidate = Settings.model_validate({**settings.model_dump(), **values})
        if candidate.watch_enabled:
            validate_source(candidate, candidate.workspace)
        with app.state.lifecycle_lock:
            restart = any(
                getattr(settings, key) != getattr(candidate, key)
                for key in (
                    "workspace",
                    "watch_enabled",
                    "retention_enabled",
                    "source_retention_enabled",
                )
            )
            restart = restart or (body.watch_enabled is True and app.state.watcher is None)
            if restart:
                stop_components(app)
            old = settings.model_dump()
            try:
                for key in values:
                    setattr(settings, key, getattr(candidate, key))
                if restart:
                    start_components(app)
                persisted = {
                    key: str(value) if isinstance(value, Path) else value
                    for key, value in values.items()
                }
                service.store.save_runtime_settings(persisted)
            except Exception:
                if restart:
                    stop_components(app)
                for key, value in old.items():
                    setattr(settings, key, value)
                if restart:
                    start_components(app)
                raise
            return config(request)

    @app.get("/api/source-folders")
    def source_folders(path: str | None = None):
        selected = Path(path).expanduser().resolve() if path else settings.workspace
        if not selected.is_dir() or not os.access(selected, os.R_OK | os.X_OK):
            raise HTTPException(400, "server folder must exist and be readable")
        folders = []
        for child in selected.iterdir():
            if child.name.startswith("."):
                continue
            try:
                candidate = validate_source(settings, child)
            except (OSError, ValueError):
                continue
            folders.append({"name": child.name, "path": str(candidate)})
        roots = [Path.home(), Path(settings.workspace.anchor)]
        if os.name == "nt":
            roots.extend(
                Path(f"{letter}:/")
                for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                if Path(f"{letter}:/").is_dir()
            )
        roots = list(dict.fromkeys(roots))
        return {
            "path": str(selected),
            "parent": str(selected.parent) if selected != selected.parent else None,
            "folders": sorted(folders, key=lambda row: row["name"].casefold()),
            "roots": [{"name": str(root), "path": str(root)} for root in roots],
        }

    @app.get("/api/retention/preview")
    def retention_preview(
        request: Request,
        source_enabled: bool | None = None,
        source_days: int | None = Query(default=None, ge=1, le=3650),
        artifact_days: int | None = Query(default=None, ge=1, le=3650),
    ):
        service = request.app.state.service
        overrides = {
            "source_retention_enabled": source_enabled,
            "source_retention_days": source_days,
            "retention_days": artifact_days,
        }
        preview_settings = Settings.model_validate(
            {
                **settings.model_dump(),
                **{key: value for key, value in overrides.items() if value is not None},
            }
        )
        with service.lock:
            active = {key for key, future in service.futures.items() if not future.done()}
            protected = {path for key in active for path in service.job_inputs[key]}
            watcher = request.app.state.watcher
            if watcher:
                with watcher.lock:
                    protected.update(watcher.pending)
            return clean_old_files(preview_settings, service.store, protected, active, dry_run=True)

    @app.get("/api/health")
    def health(request: Request):
        service = request.app.state.service
        watcher = request.app.state.watcher
        error = None
        try:
            validate_source(settings, settings.workspace)
            accessible = True
        except (OSError, ValueError) as exc:
            accessible, error = False, str(exc)
        encoder = service.encoder_health()
        pending = 0
        if watcher:
            with watcher.lock:
                pending = len(watcher.pending)
            pending += service.store.deferred_count(settings.workspace)
        return {
            "checked_at": datetime.now(UTC).isoformat(),
            "source": {
                "path": str(settings.workspace),
                "accessible": accessible,
                "watch_enabled": settings.watch_enabled,
                "pending": pending,
                "last_received_at": service.last_received_at,
                "last_received_at_source": "file_mtime",
                "last_analyzed_at": service.last_analyzed_at,
                "error": error or (watcher.error if watcher else None) or service.last_error,
            },
            "device": service.device_info(),
            "queue": service.queue_info(),
            "encoder": encoder,
        }

    @app.get("/api/gmail")
    def gmail_status(request: Request):
        intake = request.app.state.gmail
        return intake.snapshot() if intake else {"enabled": False}

    @app.get("/api/detections", response_model=list[CameraDetection])
    def latest_detections(request: Request, category: ActivityCategory = "all"):
        return request.app.state.service.store.camera_detections(category)

    @app.get("/api/cameras")
    def cameras(request: Request):
        service = request.app.state.service
        known = service.store.cameras()
        sources: dict[str, str | None] = {}
        for camera, source in known.items():
            try:
                workspace_path(settings, source)
                sources[camera] = source
            except (FileNotFoundError, ValueError):
                sources[camera] = None
        masked = set(service.masks.list())
        names = service.store.camera_names()
        videos = service.store.video_cameras()
        profiles = service.store.camera_profiles()
        freshness = service.store.camera_health()
        matching = {row.camera_id: row.captured_at for row in service.store.camera_detections()}

        def camera_health(camera):
            info = freshness.get(camera, {})
            received = info.get("received_at")
            status = "unknown"
            if received:
                age = datetime.now(UTC) - datetime.fromisoformat(received.replace("Z", "+00:00"))
                status = "healthy" if age < timedelta(minutes=10) else "stale"
            source_folder = profiles.get(camera, {}).get("source_folder")
            if source_folder is not None:
                try:
                    workspace_path(settings, source_folder, directory=True)
                except (ValueError, OSError):
                    status = "offline"
            elif camera in known and sources.get(camera) is None:
                status = "offline"
            return {
                "last_received_at": received,
                "last_analyzed_at": info.get("analyzed_at"),
                "last_received_at_source": "file_mtime",
                "last_matching_at": matching.get(camera),
                "error": info.get("error"),
                "status": status,
                "timezone": "UTC",
                "source_folder": None,
                "profile": "balanced",
                "confidence": settings.confidence,
                "inference_size": settings.inference_size,
                "categories": ["all"],
                "tile_size": 0,
                **service.effective_profile(camera),
                **profiles.get(camera, {}),
            }

        return [
            {
                "camera_id": camera,
                "name": names.get(camera),
                "source": sources.get(camera),
                "has_mask": camera in masked,
                "build_video": camera in videos,
                **camera_health(camera),
            }
            for camera in sorted(
                set(known)
                | masked
                | set(names)
                | videos
                | service.store.analysed_cameras()
                | set(profiles)
            )
        ]

    def require_camera(camera: str, service: AnalysisService):
        validate_camera(camera)
        if (
            not service.store.has_camera(camera)
            and camera not in service.masks.list()
            and camera not in service.store.camera_profiles()
        ):
            raise HTTPException(404, "camera not found")

    @app.get("/api/search/object-labels")
    def object_labels(request: Request):
        return request.app.state.service.store.object_labels()

    @app.get("/api/search/objects", response_model=ObjectSearchPage)
    def search_objects(
        request: Request,
        label: str | None = Query(default=None, min_length=1, max_length=100),
        category: ActivityCategory = "all",
        camera: str | None = Query(default=None, max_length=100),
        start: str | None = None,
        end: str | None = None,
        limit: int = Query(default=30, ge=1, le=100),
        cursor: str | None = Query(default=None, max_length=2048),
    ):
        if camera is not None:
            validate_camera(camera)
        return request.app.state.service.store.search_objects(
            label=label,
            category=category,
            camera=camera,
            start=start,
            end=end,
            limit=limit,
            cursor=cursor,
        )

    @app.get("/api/cameras/{camera}/analyses", response_model=CameraAnalysisPage)
    def camera_analyses(
        camera: str,
        request: Request,
        limit: int = Query(default=20, ge=1, le=100),
        cursor: str | None = Query(default=None, max_length=512),
        start: date | None = None,
        end: date | None = None,
        category: ActivityCategory = "all",
        status: Literal["queued", "running", "cancelling", "cancelled", "completed", "failed"]
        | None = None,
        changes_only: bool = False,
    ):
        service = request.app.state.service
        require_camera(camera, service)
        if start and end and start > end:
            raise HTTPException(400, "start must be on or before end")
        return service.store.camera_history(
            camera,
            limit,
            cursor,
            start.isoformat() if start else None,
            end.isoformat() if end else None,
            category,
            status,
            changes_only,
        )

    @app.patch("/api/cameras/{camera}")
    def update_camera(camera: str, body: CameraSettingsRequest, request: Request):
        service = request.app.state.service
        validate_camera(camera)
        if body.source_folder is None:
            require_camera(camera, service)
        else:
            if Path(body.source_folder).is_absolute() or ".." in Path(body.source_folder).parts:
                raise HTTPException(400, "camera source folder must be workspace-relative")
            folder = workspace_path(settings, body.source_folder, directory=True)
            body.source_folder = relative_path(settings, folder)
            if body.source_folder == ".":
                body.source_folder = ""
            for other, profile in service.store.camera_profiles().items():
                if other == camera or profile.get("source_folder") is None:
                    continue
                existing = settings.workspace / profile["source_folder"]
                if folder.is_relative_to(existing) or existing.is_relative_to(folder):
                    raise HTTPException(400, "camera source folders must not overlap")
            if not os.access(folder, os.R_OK | os.X_OK):
                raise HTTPException(400, "camera source folder must be readable")
        if body.build_video:
            try:
                check_ffmpeg()
            except RuntimeError as exc:
                raise HTTPException(400, str(exc)) from exc
        if "name" in body.model_fields_set:
            service.store.set_camera_name(camera, body.name)
        if body.build_video is not None:
            service.set_camera_video_enabled(camera, body.build_video)
        profile = body.model_dump(exclude_unset=True, exclude={"name", "build_video"})
        if profile:
            service.store.set_camera_profile(camera, profile)
        return next(row for row in cameras(request) if row["camera_id"] == camera)

    @app.get("/api/masks")
    def masks(request: Request):
        return request.app.state.service.masks.list()

    @app.get("/api/masks/{camera}")
    def get_mask(camera: str, request: Request):
        mask = request.app.state.service.masks.get(camera)
        if mask is None:
            raise HTTPException(404, "camera mask not found")
        return Response(mask.png, media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.put("/api/masks/{camera}")
    async def save_mask(camera: str, request: Request):
        validate_camera(camera)
        if request.headers.get("content-type", "").split(";")[0] != "image/png":
            raise HTTPException(415, "send a grayscale PNG with Content-Type: image/png")
        content = bytearray()
        async for chunk in request.stream():
            if len(content) + len(chunk) > MAX_MASK_BYTES:
                raise HTTPException(413, "mask PNG must be at most 4 MB")
            content.extend(chunk)
        mask = request.app.state.service.masks.save(camera, bytes(content))
        return {"camera_id": camera, "digest": mask.digest}

    @app.delete("/api/masks/{camera}", status_code=204)
    def delete_mask(camera: str, request: Request):
        request.app.state.service.masks.delete(camera)
        return Response(status_code=204)

    @app.get("/api/tree")
    def tree(
        path: str = "",
        search: str = Query(default="", max_length=200),
        sort: Literal["name", "newest", "oldest"] = "name",
        limit: int = Query(default=100, ge=1, le=500),
        cursor: str | None = Query(default=None, max_length=64),
    ):
        directory = workspace_path(settings, path, directory=True)
        entries = []
        for child in directory.iterdir():
            if child.name.startswith("."):
                continue
            if search.casefold() not in child.name.casefold():
                continue
            try:
                resolved = workspace_path(settings, child, directory=child.is_dir())
            except (ValueError, FileNotFoundError):
                continue
            extension = resolved.suffix.lower()
            kind = (
                "directory"
                if resolved.is_dir()
                else ("image" if extension in IMAGE_EXTENSIONS else "video")
            )
            entries.append(
                {
                    "name": child.name,
                    "path": relative_path(settings, child),
                    "kind": kind,
                    "size": 0 if kind == "directory" else resolved.stat().st_size,
                    "modified_at": resolved.stat().st_mtime,
                }
            )
        if sort == "name":
            entries.sort(key=lambda item: (item["kind"] != "directory", item["name"].casefold()))
        else:
            entries.sort(
                key=lambda item: (item["modified_at"], item["name"].casefold()),
                reverse=sort == "newest",
            )
        try:
            offset = int(cursor or "0")
            if offset < 0:
                raise ValueError()
        except ValueError as exc:
            raise ValueError("invalid library cursor") from exc
        total = len(entries)
        return {
            "path": relative_path(settings, directory),
            "entries": entries[offset : offset + limit],
            "total": total,
            "next_cursor": str(offset + limit) if offset + limit < total else None,
        }

    @app.get("/api/file")
    def file(path: str):
        return FileResponse(workspace_path(settings, path))

    @app.post("/api/analyze/image", status_code=202)
    def image(body: ImageRequest, request: Request):
        return request.app.state.service.submit("image", body.path)

    @app.post("/api/analyze/compare", status_code=202)
    def comparison(body: CompareRequest, request: Request):
        # A is the reference (before), B is the current (after).
        return request.app.state.service.submit("compare", body.b, body.a)

    @app.post("/api/analyze/video", status_code=202)
    def video(body: ImageRequest, request: Request):
        return request.app.state.service.submit("video", body.path)

    @app.get("/api/jobs")
    def jobs(request: Request, limit: int = Query(default=50, ge=1, le=100), summary: bool = False):
        store = request.app.state.service.store
        return store.recent_summaries(limit) if summary else store.recent(limit)

    @app.get("/api/activity", response_model=list[CameraActivity])
    def activity(request: Request, category: ActivityCategory = "all"):
        return request.app.state.service.store.camera_activity(category)

    @app.get("/api/jobs/{identity}")
    def job(identity: str, request: Request):
        result = request.app.state.service.store.get(identity)
        if result is None:
            raise HTTPException(404, "job not found")
        return result

    @app.post("/api/jobs/{identity}/cancel", status_code=202)
    def cancel_job(identity: str, request: Request):
        service = request.app.state.service
        existing = service.store.get(identity)
        if existing is None:
            raise HTTPException(404, "job not found")
        if existing["status"] in {"completed", "failed", "cancelled"}:
            raise HTTPException(409, f"job is already {existing['status']}")
        return service.cancel(identity)

    @app.get("/api/jobs/{identity}/artifacts/{name}")
    def artifact(identity: str, name: str, request: Request):
        job = request.app.state.service.store.get(identity)
        if job is None or job["status"] != "completed":
            raise HTTPException(404, "completed result not found")
        filename = job["result"]["artifacts"].get(name)
        if filename is None:
            raise HTTPException(404, "artifact not found")
        path = artifact_path(settings.output, identity, filename)
        if path is None or not path.is_file():
            raise HTTPException(404, "artifact not found")
        return FileResponse(path)

    dist = web_dist or Path(__file__).resolve().parents[2] / "web" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="web")
    else:

        @app.get("/")
        def unbuilt_ui():
            return JSONResponse(
                {"detail": "Build the UI first: cd web && npm ci && npm run build"},
                status_code=503,
            )

    return app
