import logging
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from reowork.config import IMAGE_EXTENSIONS, Settings
from reowork.ffmpeg import check_ffmpeg
from reowork.files import relative_path, workspace_path
from reowork.gmail import GmailIntake
from reowork.masks import MAX_MASK_BYTES, validate_camera
from reowork.models import ActivityCategory, CameraActivity, CameraAnalysisPage, CameraDetection
from reowork.pipeline import AnalysisService
from reowork.retention import RETENTION_DAYS, DailyCleanup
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
    analyze_videos: StrictBool


class CameraSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, max_length=80)
    build_video: StrictBool | None = None

    @model_validator(mode="after")
    def require_setting(self):
        if not self.model_fields_set:
            raise ValueError("provide a camera name or build_video setting")
        if "build_video" in self.model_fields_set and self.build_video is None:
            raise ValueError("build_video must be a boolean")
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
        settings.workspace.mkdir(parents=True, exist_ok=True)
        app.state.service = service if service is not None else AnalysisService(settings)
        with ExitStack() as resources:
            resources.callback(app.state.service.close)
            watcher = (
                DirectoryWatcher(settings, app.state.service) if settings.watch_enabled else None
            )
            gmail = GmailIntake(settings, app.state.service) if settings.gmail.enabled else None
            cleanup = DailyCleanup(app.state.service) if settings.retention_enabled else None
            app.state.gmail = gmail
            for component in (watcher, gmail, cleanup):
                if component is not None:
                    component.start()
                    resources.callback(component.stop)
            yield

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

    @app.get("/api/config")
    def config(request: Request):
        service = request.app.state.service
        return {
            "workspace": settings.workspace.name,
            "watch_enabled": settings.watch_enabled,
            "reference_mode": settings.reference_mode,
            "model": settings.model,
            "video_encoder": settings.video_encoder,
            "device": service.device_info(),
            "queue_depth": service.queue_depth(),
            "analyze_videos": settings.analyze_videos,
            "retention": {
                "enabled": settings.retention_enabled,
                "days": RETENTION_DAYS,
                **service.store.retention_status(),
            },
        }

    @app.patch("/api/config")
    def update_config(body: AnalysisSettingsRequest, request: Request):
        request.app.state.service.set_video_analysis_enabled(body.analyze_videos)
        return config(request)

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
        return [
            {
                "camera_id": camera,
                "name": names.get(camera),
                "source": sources.get(camera),
                "has_mask": camera in masked,
                "build_video": camera in videos,
            }
            for camera in sorted(
                set(known) | masked | set(names) | videos | service.store.analysed_cameras()
            )
        ]

    def require_camera(camera: str, service: AnalysisService):
        validate_camera(camera)
        if not service.store.has_camera(camera) and camera not in service.masks.list():
            raise HTTPException(404, "camera not found")

    @app.get("/api/cameras/{camera}/analyses", response_model=CameraAnalysisPage)
    def camera_analyses(
        camera: str,
        request: Request,
        limit: int = Query(default=20, ge=1, le=100),
        cursor: str | None = Query(default=None, max_length=512),
    ):
        service = request.app.state.service
        require_camera(camera, service)
        return service.store.camera_history(camera, limit, cursor)

    @app.patch("/api/cameras/{camera}")
    def update_camera(camera: str, body: CameraSettingsRequest, request: Request):
        service = request.app.state.service
        require_camera(camera, service)
        if body.build_video:
            try:
                check_ffmpeg()
            except RuntimeError as exc:
                raise HTTPException(400, str(exc)) from exc
        if "name" in body.model_fields_set:
            service.store.set_camera_name(camera, body.name)
        if body.build_video is not None:
            service.set_camera_video_enabled(camera, body.build_video)
        return {
            "camera_id": camera,
            "name": service.store.camera_names().get(camera),
            "build_video": camera in service.store.video_cameras(),
        }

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
    def tree(path: str = ""):
        directory = workspace_path(settings, path, directory=True)
        entries = []
        for child in directory.iterdir():
            if child.name.startswith("."):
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
                }
            )
        entries.sort(key=lambda item: (item["kind"] != "directory", item["name"].lower()))
        return {"path": relative_path(settings, directory), "entries": entries}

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
        if existing["status"] in {"completed", "failed"}:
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
        return FileResponse(settings.output / identity / filename)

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
