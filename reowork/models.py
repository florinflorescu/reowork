from typing import Literal

from pydantic import BaseModel, Field

BBox = tuple[float, float, float, float]
ActivityCategory = Literal["all", "people", "vehicles", "animals"]


class Detection(BaseModel):
    label: str
    confidence: float
    bbox: BBox
    track_id: int | None = None


class Change(BaseModel):
    kind: Literal["appeared", "disappeared", "moved", "unchanged"]
    label: str
    before: Detection | None = None
    after: Detection | None = None
    displacement: tuple[float, float] | None = None


class Comparison(BaseModel):
    changes: list[Change]
    motion_regions: list[BBox]
    reference_size: tuple[int, int]
    current_size: tuple[int, int]


class Track(BaseModel):
    track_id: int
    label: str
    first_frame: int
    last_frame: int
    trajectory: list[tuple[int, float, float]] = Field(default_factory=list)
    displacement: tuple[float, float] = (0, 0)


class Snapshot(BaseModel):
    source: str
    captured_at: str
    detections: list[Detection]


class SnapshotComparison(BaseModel):
    source: str
    reference: str
    captured_at: str
    comparison: Comparison
    artifact: str


class SnapshotVideo(BaseModel):
    artifact: str
    hold_seconds: float
    duration_seconds: float
    width: int
    height: int
    size_bytes: int


class Investigation(BaseModel):
    window_seconds: int = 600
    window_start: str
    captured_at: str
    snapshots: list[Snapshot] = Field(default_factory=list)
    steps: list[SnapshotComparison] = Field(default_factory=list)
    video: SnapshotVideo | None = None


class Analysis(BaseModel):
    id: str
    kind: Literal["image", "compare", "video"]
    source: str
    reference: str | None = None
    detections: list[Detection] = Field(default_factory=list)
    comparison: Comparison | None = None
    investigation: Investigation | None = None
    tracks: list[Track] = Field(default_factory=list)
    frame_count: int | None = None
    fps: float | None = None
    artifacts: dict[str, str] = Field(default_factory=dict)
    masks: dict[str, str] = Field(
        default_factory=dict, description="Camera ID to mask digest used by this analysis"
    )


class ActivityChange(BaseModel):
    kind: Literal["appeared", "disappeared", "moved"]
    label: str
    count: int


class CameraActivity(BaseModel):
    job_id: str
    camera_id: str
    folder: str
    source: str
    captured_at: str = Field(description="NVR camera-local YYYYMMDDHHMMSS, without a timezone")
    created_at: str
    changes: list[ActivityChange]
    artifact: str = "annotated"


class ObjectCount(BaseModel):
    label: str
    count: int


class ObjectOffset(BaseModel):
    label: str
    start_seconds: float | None
    end_seconds: float | None
    track_id: int | None


class ObjectSearchItem(BaseModel):
    job_id: str
    source: str
    kind: Literal["image", "video"]
    camera_id: str | None
    captured_at: str
    timezone: str
    capture_time_source: str
    artifact: str | None
    artifact_available: bool
    detections: list[ObjectCount]
    offsets: list[ObjectOffset]


class ObjectSearchCoverage(BaseModel):
    indexed_sources: int
    unsearchable_sources: int
    notes: list[str]


class ObjectSearchPage(BaseModel):
    items: list[ObjectSearchItem]
    next_cursor: str | None = None
    coverage: ObjectSearchCoverage


class CameraDetection(BaseModel):
    job_id: str
    camera_id: str
    folder: str
    source: str
    captured_at: str
    created_at: str
    detections: list[ObjectCount]
    artifact: str = "annotated"
    capture_time_source: Literal["camera_clock", "file_mtime"] = "camera_clock"
    timezone: str = "UTC"


class CameraAnalysis(BaseModel):
    id: str
    kind: Literal["image", "compare", "video"]
    source: str
    folder: str
    captured_at: str
    created_at: str
    status: Literal["queued", "running", "cancelling", "cancelled", "completed", "failed"]
    progress: float
    stage: str
    error: str | None
    snapshots: int
    has_video: bool
    artifact: str | None = None
    capture_time_source: Literal["camera_clock", "file_mtime"] = "camera_clock"
    timezone: str = "UTC"


class CameraAnalysisPage(BaseModel):
    items: list[CameraAnalysis]
    next_cursor: str | None = None


class JobSummary(BaseModel):
    id: str
    kind: Literal["image", "compare", "video"]
    source: str
    reference: str | None
    status: Literal["queued", "running", "cancelling", "cancelled", "completed", "failed"]
    progress: float
    stage: str
    error: str | None
    created_at: str
