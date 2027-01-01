import os
import re
from email.utils import parseaddr
from ipaddress import ip_address
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".m4v", ".webm"}


class GmailSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    label: str = Field(default="CameraUploads", min_length=1)
    sender: str | None = None
    client_secret: Path | None = None
    poll_seconds: float = Field(default=60, ge=5, le=3600)
    process_existing: bool = False
    permanent_delete: bool = False
    max_attachment_mb: int = Field(default=50, ge=1, le=100)

    @model_validator(mode="after")
    def validate_filter(self):
        self.label = self.label.strip()
        if not self.label:
            raise ValueError("gmail.label must not be empty")
        if self.sender is not None:
            self.sender = self.sender.strip().casefold()
            if parseaddr(self.sender)[1] != self.sender or "@" not in self.sender:
                raise ValueError("gmail.sender must be a single email address")
        return self


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace: Path = Path("workspace")
    output: Path = Path(".reowork")
    model: str = "yolo26s.pt"
    inference_size: int = Field(default=1280, ge=320, le=4096)
    confidence: float = Field(default=0.35, gt=0, le=1)
    device: str = "cpu"
    half: bool | None = None
    video_encoder: Literal["libx264", "nvenc", "auto"] = "libx264"
    reference_mode: Literal["previous", "fixed"] = "previous"
    reference_image: Path | None = None
    stable_seconds: float = Field(default=3, gt=0)
    pixel_threshold: int = Field(default=35, ge=1, le=255)
    min_motion_area: int = Field(default=150, ge=1)
    movement_pixels: float = Field(default=12, gt=0)
    match_distance_ratio: float = Field(default=0.2, gt=0, le=1)
    watch_enabled: bool = False
    analyze_videos: bool = True
    setup_complete: bool = False
    retention_enabled: bool = False
    source_retention_enabled: bool = False
    retention_days: int = Field(default=2, ge=1, le=3650)
    source_retention_days: int = Field(default=2, ge=1, le=3650)
    queue_capacity: int = Field(default=32, ge=1, le=1000)
    recent_image_priority: bool = False
    watcher_max_pending: int = Field(default=1000, ge=1, le=10000)
    watcher_max_retries: int = Field(default=3, ge=0, le=10)
    listen_host: str = "127.0.0.1"
    allowed_hosts: list[str] = Field(default_factory=list)
    gmail: GmailSettings = Field(default_factory=GmailSettings)

    @field_validator("listen_host")
    @classmethod
    def validate_listen_host(cls, value: str) -> str:
        return value if value == "localhost" else str(ip_address(value))

    @field_validator("allowed_hosts")
    @classmethod
    def validate_allowed_hosts(cls, values: list[str]) -> list[str]:
        hosts = [value.strip().lower() for value in values]
        if any(
            host != "*" and not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host)
            for host in hosts
        ):
            raise ValueError(
                "allowed_hosts must contain exact IPv4 addresses, DNS names, or '*', no ports"
            )
        return hosts

    @model_validator(mode="after")
    def validate_paths(self):
        self.workspace = self.workspace.expanduser().resolve()
        self.output = self.output.expanduser().resolve()
        if self.workspace in {Path(self.workspace.anchor), Path.home().resolve()}:
            raise ValueError("workspace must not be a filesystem root or home directory")
        if self.workspace == self.output or self.workspace.is_relative_to(self.output):
            raise ValueError("output must not equal or contain the workspace")
        if self.reference_mode == "fixed" and self.reference_image is None:
            raise ValueError("reference_image is required in fixed mode")
        if self.reference_image is not None:
            self.reference_image = self.reference_image.expanduser().resolve()
            if not self.reference_image.is_relative_to(self.workspace):
                raise ValueError("reference_image must be within the workspace")
            if not self.reference_image.is_file():
                raise ValueError("reference_image does not exist")
        if self.gmail.client_secret is not None:
            self.gmail.client_secret = self.gmail.client_secret.expanduser().resolve()
            if self.gmail.client_secret.is_relative_to(self.workspace):
                raise ValueError("Gmail OAuth credentials must be outside the media workspace")
        return self

    @property
    def gmail_directory(self) -> Path:
        return self.workspace / "gmail"

    @property
    def gmail_token(self) -> Path:
        return self.output / "secrets" / "gmail-token.json"


def load_settings(path: Path | None = None) -> Settings:
    selected = path or (
        Path(os.environ["REOWORK_CONFIG"]) if "REOWORK_CONFIG" in os.environ else None
    )
    data = {}
    if selected is not None:
        with selected.open(encoding="utf-8-sig") as handle:
            data = yaml.safe_load(handle) or {}
        if not isinstance(data, dict):
            raise ValueError("configuration must be a YAML mapping")
        for name in ("workspace", "output", "reference_image"):
            if data.get(name) is not None:
                candidate = Path(data[name]).expanduser()
                data[name] = (
                    candidate if candidate.is_absolute() else selected.resolve().parent / candidate
                )
        gmail = data.get("gmail", {})
        if isinstance(gmail, dict) and gmail.get("client_secret"):
            candidate = Path(gmail["client_secret"]).expanduser()
            gmail["client_secret"] = (
                candidate if candidate.is_absolute() else selected.resolve().parent / candidate
            )
    return Settings.model_validate(data)


def validate_source(settings: Settings, value: str | Path) -> Path:
    path = Path(value).expanduser().resolve()
    if path in {Path(path.anchor), Path.home().resolve()}:
        raise ValueError("source must not be a filesystem root or home directory")
    Settings.model_validate({**settings.model_dump(), "workspace": path})
    if not path.is_dir() or not os.access(path, os.R_OK | os.X_OK):
        raise ValueError("source folder must exist and be readable")
    # Opening the directory catches unavailable network mounts and permission failures.
    with os.scandir(path):
        pass
    return path
