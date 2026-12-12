import cv2
import numpy as np
import pytest

from reowork.compare import compare
from reowork.models import Detection


def detection(label, x, y=20, size=20):
    return Detection(label=label, confidence=0.9, bbox=(x, y, x + size, y + size))


def test_object_changes_and_motion_regions(settings):
    before = np.zeros((200, 300, 3), dtype=np.uint8)
    after = before.copy()
    cv2.rectangle(before, (20, 20), (40, 40), (255, 255, 255), -1)
    cv2.rectangle(after, (50, 20), (70, 40), (255, 255, 255), -1)
    result = compare(
        before,
        after,
        [detection("person", 20), detection("car", 150), detection("dog", 100)],
        [detection("person", 50), detection("car", 151), detection("cat", 100)],
        settings,
    )
    changes = {c.label: c for c in result.changes}
    assert changes["person"].kind == "moved"
    assert changes["person"].displacement == (30, 0)
    assert changes["car"].kind == "unchanged"
    assert changes["dog"].kind == "disappeared"
    assert changes["cat"].kind == "appeared"
    assert len(result.motion_regions) == 2


def test_resolution_scaling_is_not_movement(settings):
    frame = np.zeros((200, 300, 3), dtype=np.uint8)
    result = compare(
        frame,
        cv2.resize(frame, (600, 400)),
        [detection("person", 20)],
        [detection("person", 40, y=40, size=40)],
        settings,
    )
    assert result.changes[0].kind == "unchanged"
    assert result.changes[0].displacement == (0, 0)
    assert result.motion_regions == []


def test_one_to_one_matching_and_distance_gate(settings):
    frame = np.zeros((200, 300, 3), dtype=np.uint8)
    result = compare(
        frame,
        frame,
        [detection("person", 10), detection("person", 50)],
        [detection("person", 52), detection("person", 12), detection("person", 280)],
        settings,
    )
    assert [c.kind for c in result.changes].count("unchanged") == 2
    assert [c.kind for c in result.changes].count("appeared") == 1


@pytest.mark.parametrize(
    "before,after", [([], []), ([detection("car", 10)], []), ([], [detection("car", 10)])]
)
def test_empty_detection_sets(settings, before, after):
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    result = compare(frame, frame, before, after, settings)
    assert len(result.changes) == len(before) + len(after)


def test_reject_different_aspect_ratio(settings):
    with pytest.raises(ValueError, match="aspect ratio"):
        compare(
            np.zeros((100, 200, 3), np.uint8), np.zeros((200, 200, 3), np.uint8), [], [], settings
        )
