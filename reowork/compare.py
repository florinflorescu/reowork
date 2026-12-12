import math

import cv2
import numpy as np
from scipy.optimize import linear_sum_assignment

from reowork.config import Settings
from reowork.detector import Frame
from reowork.models import BBox, Change, Comparison, Detection


def center(box: BBox) -> tuple[float, float]:
    return ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)


def iou(a: BBox, b: BBox) -> float:
    intersection = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(
        0, min(a[3], b[3]) - max(a[1], b[1])
    )
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - intersection
    return intersection / union if union > 0 else 0


def compare(
    reference: Frame,
    current: Frame,
    before: list[Detection],
    after: list[Detection],
    settings: Settings,
) -> Comparison:
    h, w = current.shape[:2]
    rh, rw = reference.shape[:2]
    if abs((rw / rh) / (w / h) - 1) > 0.02:
        raise ValueError("images must show the same view with the same aspect ratio")
    aligned = cv2.resize(reference, (w, h))
    scaled = [
        detection.model_copy(
            update={
                "bbox": (
                    detection.bbox[0] * w / rw,
                    detection.bbox[1] * h / rh,
                    detection.bbox[2] * w / rw,
                    detection.bbox[3] * h / rh,
                )
            }
        )
        for detection in before
    ]
    gray_before = cv2.GaussianBlur(cv2.cvtColor(aligned, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    gray_after = cv2.GaussianBlur(cv2.cvtColor(current, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    diff = cv2.absdiff(gray_before, gray_after)
    _, mask = cv2.threshold(diff, settings.pixel_threshold, 255, cv2.THRESH_BINARY)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    regions = []
    for contour in contours:
        if cv2.contourArea(contour) >= settings.min_motion_area:
            x, y, bw, bh = cv2.boundingRect(contour)
            regions.append((float(x), float(y), float(x + bw), float(y + bh)))

    diagonal = math.hypot(w, h)
    costs = np.full((len(scaled), len(after)), 1e6)
    for i, old in enumerate(scaled):
        for j, new in enumerate(after):
            if old.label != new.label:
                continue
            distance = math.dist(center(old.bbox), center(new.bbox)) / diagonal
            overlap = iou(old.bbox, new.bbox)
            if distance <= settings.match_distance_ratio or overlap > 0.1:
                costs[i, j] = distance + (1 - overlap) * 0.25
    rows, columns = linear_sum_assignment(costs)
    paired_before, paired_after = set(), set()
    changes = []
    for i, j in zip(rows.tolist(), columns.tolist(), strict=True):
        if costs[i, j] >= 1e6:
            continue
        old, new = scaled[i], after[j]
        a, b = center(old.bbox), center(new.bbox)
        displacement = (b[0] - a[0], b[1] - a[1])
        changes.append(
            Change(
                kind="moved"
                if math.hypot(*displacement) >= settings.movement_pixels
                else "unchanged",
                label=new.label,
                before=old,
                after=new,
                displacement=displacement,
            )
        )
        paired_before.add(i)
        paired_after.add(j)
    changes.extend(
        Change(kind="disappeared", label=d.label, before=d)
        for i, d in enumerate(scaled)
        if i not in paired_before
    )
    changes.extend(
        Change(kind="appeared", label=d.label, after=d)
        for j, d in enumerate(after)
        if j not in paired_after
    )
    return Comparison(
        changes=changes,
        motion_regions=sorted(regions),
        reference_size=(rw, rh),
        current_size=(w, h),
    )
