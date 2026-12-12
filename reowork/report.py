import errno
import logging
import shutil
from pathlib import Path

import cv2
import numpy as np

from reowork.compare import center
from reowork.detector import Frame
from reowork.files import durable_write
from reowork.models import Analysis, BBox, Detection

COLORS = {
    "appeared": (90, 210, 70),
    "disappeared": (80, 80, 240),
    "moved": (0, 190, 255),
    "unchanged": (200, 160, 100),
}
logger = logging.getLogger(__name__)


def box(frame: Frame, bounds: BBox, label: str, color: tuple[int, int, int]):
    x1, y1, x2, y2 = (round(v) for v in bounds)
    cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
    cv2.putText(
        frame,
        label,
        (max(0, x1), max(14, y1 - 6)),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.5,
        color,
        1,
        cv2.LINE_AA,
    )


def draw_detections(frame: Frame, detections: list[Detection]) -> Frame:
    canvas = frame.copy()
    for detection in detections:
        identity = f" #{detection.track_id}" if detection.track_id is not None else ""
        box(
            canvas,
            detection.bbox,
            f"{detection.label}{identity} {detection.confidence:.0%}",
            (90, 210, 70),
        )
    return canvas


def annotate(frame: Frame, result: Analysis) -> Frame:
    if result.comparison is None:
        return draw_detections(frame, result.detections)
    canvas = frame.copy()
    for region in result.comparison.motion_regions:
        box(canvas, region, "pixel change", (200, 100, 200))
    for change in result.comparison.changes:
        detection = change.after or change.before
        if detection is None:
            continue
        color = COLORS[change.kind]
        box(canvas, detection.bbox, f"{change.label}: {change.kind}", color)
        if change.kind == "moved" and change.before and change.after:
            start = tuple(round(v) for v in center(change.before.bbox))
            end = tuple(round(v) for v in center(change.after.bbox))
            cv2.arrowedLine(canvas, start, end, color, 2, tipLength=0.2)
    return canvas


def draw_trail(frame: Frame, points: list[tuple[int, float, float]]):
    if len(points) > 1:
        coordinates = np.array([[round(x), round(y)] for _, x, y in points[-60:]], dtype=np.int32)
        cv2.polylines(frame, [coordinates], False, (255, 180, 40), 2, cv2.LINE_AA)


def save_snapshot_annotation(
    directory: Path, name: str, fingerprint: str, frame: Frame, result: Analysis
):
    shared = directory.parent / "snapshots" / f"{fingerprint}.jpg"
    if not shared.is_file():
        ok, encoded = cv2.imencode(".jpg", annotate(frame, result))
        if not ok:
            raise OSError("could not encode lookback annotated image")
        durable_write(shared, encoded.tobytes())
    destination = directory / name
    try:
        destination.hardlink_to(shared)
    except OSError as exc:
        if exc.errno not in {errno.EXDEV, errno.EPERM, errno.EACCES, errno.ENOTSUP, errno.EINVAL}:
            raise
        logger.warning("Snapshot hard links unavailable; copying annotation: %s", exc)
        shutil.copyfile(shared, destination)


def save_report(directory: Path, result: Analysis, frame: Frame | None = None):
    if frame is not None:
        if not cv2.imwrite(str(directory / "annotated.jpg"), annotate(frame, result)):
            raise OSError("could not write annotated image")
        result.artifacts["annotated"] = "annotated.jpg"
    result.artifacts["json"] = "result.json"
    temporary = directory / "result.json.tmp"
    temporary.write_text(result.model_dump_json(indent=2))
    temporary.replace(directory / "result.json")
