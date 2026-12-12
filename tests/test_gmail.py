import base64
import copy
import csv
from unittest.mock import Mock

import pytest

from reowork.gmail import GmailClient, GmailIntake
from reowork.models import Detection
from reowork.watcher import DirectoryWatcher


def encoded(content):
    return {"data": base64.urlsafe_b64encode(content).decode().rstrip("="), "size": len(content)}


def mail(content, *, date=2000, sender="camera@example.com", filename="photo.jpg"):
    return {
        "internalDate": str(date),
        "labelIds": ["label-camera"],
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [{"name": "From", "value": sender}],
            "parts": [{"filename": filename, "mimeType": "image/jpeg", "body": encoded(content)}],
        },
    }


class FakeMailbox:
    account = "owner@example.com"

    def __init__(self, messages):
        self.messages = messages
        self.deleted = []
        self.downloads = 0
        self.after = []
        self.fail_download = False
        self.fail_delete = False
        self.before_delete = lambda: None
        self.remote = {}

    def label_id(self, name):
        assert name == "CameraUploads"
        return "label-camera"

    def message_ids(self, label, after_ms):
        self.after.append(after_ms)
        yield from list(self.messages)

    def message(self, identity, *, metadata=False):
        return copy.deepcopy(self.messages[identity])

    def attachment(self, identity, attachment_id):
        self.downloads += 1
        if self.fail_download:
            raise OSError("attachment network failure")
        return self.remote[attachment_id]

    def delete(self, identity):
        self.before_delete()
        if self.fail_delete:
            raise OSError("delete network failure")
        self.deleted.append(identity)
        del self.messages[identity]


@pytest.fixture
def intake(settings, service, images):
    settings.gmail.process_existing = True
    mailbox = FakeMailbox({"message-one": mail(images[0].read_bytes())})
    return GmailIntake(settings, service, mailbox)


def test_default_keep_email_and_restart_deduplication(intake, settings, service, detector):
    intake.poll_once()
    assert intake.client.deleted == []
    assert intake.store.status(intake.client.account, "message-one") == "processed"
    calls = detector.calls
    restarted = GmailIntake(settings, service, intake.client)
    restarted.poll_once()
    assert detector.calls == calls
    assert len(service.store.recent()) == 1
    with (settings.output / "gmail-detections.csv").open(newline="") as handle:
        assert len(list(csv.DictReader(handle))) == 1


@pytest.mark.parametrize(
    "subject, camera",
    [
        ("Motion detected [Daniel]", "Daniel"),
        ("[Front Gate] Motion detected", "Front Gate"),
        ('[ Gate, "East" ] alert [other]', 'Gate, "East"'),
        ("=?utf-8?b?W0dyxINkaW7Eg10=?=", "Gr\u0103din\u0103"),
        ("Motion detected", "Unknown"),
    ],
)
def test_detection_log_uses_subject_camera_and_received_timestamp(
    intake, settings, subject, camera
):
    intake.client.messages["message-one"]["payload"]["headers"].append(
        {"name": "sUbJeCt", "value": subject}
    )
    intake.poll_once()
    with (settings.output / "gmail-detections.csv").open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]["Timestamp"] == "1970-01-01T00:00:02.000Z"
    assert rows[0]["Camera"] == camera
    assert rows[0]["Objects"] == "person: 1"
    assert (settings.workspace / rows[0]["File"]).is_file()


@pytest.mark.parametrize(
    "labels, summary",
    [
        ([], "No objects detected above confidence threshold"),
        (["person", "cat", "person"], "cat: 1; person: 2"),
    ],
)
def test_detection_log_summarizes_objects(intake, settings, detector, labels, summary):
    detector.detect = lambda frame: [
        Detection(label=label, confidence=0.9, bbox=(0, 0, 10, 10)) for label in labels
    ]
    intake.poll_once()
    with (settings.output / "gmail-detections.csv").open(newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["Objects"] == summary


def test_detection_log_reports_video_tracks(intake, settings, clip):
    intake.client.messages["message-one"] = mail(clip.read_bytes(), filename="clip.avi")
    intake.poll_once()
    with (settings.output / "gmail-detections.csv").open(newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["Objects"] == "person: 1"
    assert intake.snapshot()["messages"] == {"processed": 1}


@pytest.mark.parametrize("permanent_delete", [False, True])
@pytest.mark.parametrize("filename", ["clip.AVI", ""])
def test_disabled_gmail_videos_are_retained_and_resume_without_reanalyzing_images(
    intake, settings, service, detector, clip, permanent_delete, filename
):
    settings.gmail.permanent_delete = permanent_delete
    video = mail(clip.read_bytes(), filename=filename)["payload"]["parts"][0]
    video["mimeType"] = "video/x-msvideo"
    intake.client.remote["video-attachment"] = video["body"]
    video["body"] = {"attachmentId": "video-attachment"}
    intake.client.messages["message-one"]["payload"]["parts"].append(video)
    service.set_video_analysis_enabled(False)
    intake.poll_once()
    image_job = service.store.recent()[0]
    assert len(service.store.recent()) == 1
    assert image_job["kind"] == "image"
    assert intake.client.downloads == 0
    assert intake.client.deleted == []
    assert intake.snapshot()["messages"] == {"skipped_videos": 1}
    calls = detector.calls
    intake.poll_once()
    assert detector.calls == calls
    service.set_video_analysis_enabled(True)
    intake.poll_once()
    assert intake.client.downloads == 1
    assert detector.starts == 1
    assert len(service.store.recent()) == 2
    assert service.store.get(image_job["id"])["status"] == "completed"
    assert intake.client.deleted == (["message-one"] if permanent_delete else [])
    with (settings.output / "gmail-detections.csv").open(newline="") as handle:
        assert len(list(csv.DictReader(handle))) == 2


def test_video_only_gmail_is_skipped_without_download_or_analysis(intake, settings, service):
    settings.gmail.permanent_delete = True
    intake.client.messages["message-one"] = mail(b"video", filename="clip.mp4")
    service.set_video_analysis_enabled(False)
    intake.poll_once()
    assert service.store.recent() == []
    assert intake.client.deleted == []
    assert intake.snapshot()["messages"] == {"skipped_videos": 1}
    assert not settings.gmail_directory.exists()


def test_detection_log_write_failure_retains_email_and_retries(
    intake, settings, detector, monkeypatch
):
    from reowork import gmail_store

    with monkeypatch.context() as patch:
        patch.setattr(gmail_store, "durable_write", Mock(side_effect=OSError("disk full")))
        intake.poll_once()
    assert intake.snapshot()["messages"] == {"failed": 1}
    assert "disk full" in intake.snapshot()["error"]
    assert intake.client.deleted == []
    calls = detector.calls
    intake.poll_once()
    assert detector.calls == calls
    assert intake.snapshot()["messages"] == {"processed": 1}
    with (settings.output / "gmail-detections.csv").open(newline="") as handle:
        assert len(list(csv.DictReader(handle))) == 1
    (settings.output / "gmail-detections.csv").unlink()
    gmail_store.GmailStore(intake.service.store)
    assert (settings.output / "gmail-detections.csv").is_file()


def test_delete_only_after_all_attachments_and_reports_are_saved(intake, settings, service, images):
    settings.gmail.permanent_delete = True
    message = intake.client.messages["message-one"]
    message["payload"]["parts"].append(mail(images[1].read_bytes())["payload"]["parts"][0])

    def check_outputs():
        jobs = service.store.recent()
        assert len(jobs) == 2
        for job in jobs:
            assert job["status"] == "completed"
            assert (settings.workspace / job["source"]).is_file()
            assert (settings.output / job["id"] / "annotated.jpg").is_file()
        assert intake.store.status(intake.client.account, "message-one") == "processed"

    intake.client.before_delete = check_outputs
    intake.poll_once()
    assert intake.client.deleted == ["message-one"]
    assert intake.store.status(intake.client.account, "message-one") == "deleted"
    assert intake.snapshot()["messages"]["deleted"] == 1
    paths = [job["source"] for job in service.store.recent()]
    assert len(set(paths)) == 2  # Identical attachment names must not overwrite one another.


def test_failed_second_attachment_retains_mail_and_does_not_redo_first(intake, settings, detector):
    settings.gmail.permanent_delete = True
    second = mail(b"bad image")["payload"]["parts"][0]
    intake.client.messages["message-one"]["payload"]["parts"].append(second)
    intake.poll_once()
    assert intake.client.deleted == []
    assert intake.store.status(intake.client.account, "message-one") == "failed"
    assert "cannot decode image" in intake.snapshot()["error"]
    successful_calls = detector.calls
    intake.poll_once()
    assert detector.calls == successful_calls
    with (settings.output / "gmail-detections.csv").open(newline="") as handle:
        assert len(list(csv.DictReader(handle))) == 1


def test_remote_download_and_delete_retry_without_duplicate_analysis(intake, settings, detector):
    settings.gmail.permanent_delete = True
    body = intake.client.messages["message-one"]["payload"]["parts"][0]["body"]
    intake.client.remote["attachment-one"] = body
    intake.client.messages["message-one"]["payload"]["parts"][0]["body"] = {
        "attachmentId": "attachment-one",
        "size": body["size"],
    }
    intake.client.fail_download = True
    intake.poll_once()
    assert intake.client.deleted == []
    assert detector.calls == 0
    intake.client.fail_download = False
    intake.client.fail_delete = True
    intake.poll_once()
    assert intake.client.deleted == []
    calls, downloads = detector.calls, intake.client.downloads
    intake.client.fail_delete = False
    intake.poll_once()
    assert intake.client.deleted == ["message-one"]
    assert detector.calls == calls
    assert intake.client.downloads == downloads


@pytest.mark.parametrize("failure", ["unsupported", "oversized", "corrupt"])
def test_invalid_attachments_never_allow_deletion(intake, settings, failure):
    settings.gmail.permanent_delete = True
    part = intake.client.messages["message-one"]["payload"]["parts"][0]
    if failure == "unsupported":
        part["filename"] = "important.pdf"
    elif failure == "oversized":
        part["body"]["size"] = 100 * 1024 * 1024
    else:
        part["body"]["data"] = "invalid%base64"
    intake.poll_once()
    assert intake.client.deleted == []
    assert intake.store.status(intake.client.account, "message-one") == "failed"


def test_filter_baseline_survives_restart_and_checks_sender_label(
    intake, settings, service, images
):
    settings.gmail.process_existing = False
    settings.gmail.sender = "camera@example.com"
    intake.started_ms = 1000
    intake.client.messages.update(
        {
            "old": mail(images[0].read_bytes(), date=999),
            "wrong-sender": mail(images[0].read_bytes(), sender="other@example.com"),
            "wrong-label": {**mail(images[0].read_bytes()), "labelIds": ["other"]},
        }
    )
    intake.poll_once()
    assert len(service.store.recent()) == 1
    restarted = GmailIntake(settings, service, intake.client)
    restarted.started_ms = 9000
    intake.client.messages["offline-arrival"] = mail(images[0].read_bytes(), date=3000)
    restarted.poll_once()
    assert intake.client.after[-1] == 1000
    assert len(service.store.recent()) == 2


def test_mime_inline_without_filename_and_untrusted_filenames_stay_local(intake, settings):
    settings.gmail.permanent_delete = True
    part = intake.client.messages["message-one"]["payload"]["parts"][0]
    part["filename"] = ""
    extra = copy.deepcopy(part)
    extra["filename"] = "../../outside.jpg"
    part_without_extension = copy.deepcopy(part)
    part_without_extension["filename"] = "photo"
    intake.client.messages["message-one"]["payload"]["parts"] += [extra, part_without_extension]
    intake.poll_once()
    assert intake.client.deleted == ["message-one"]
    for job in intake.service.store.recent():
        path = settings.workspace / job["source"]
        assert path.is_relative_to(settings.gmail_directory)
        assert path.suffix == ".jpg"


def test_missing_local_report_is_repaired_before_permanent_deletion(intake, settings):
    intake.poll_once()
    job = intake.service.store.recent()[0]
    (settings.output / job["id"] / "annotated.jpg").unlink()
    settings.gmail.permanent_delete = True
    intake.client.before_delete = lambda: (
        pytest.fail("missing original")
        if not list(settings.gmail_directory.rglob("*.jpg"))
        else None
    )
    intake.poll_once()
    assert intake.client.deleted == ["message-one"]
    completed = intake.service.store.recent()[0]
    assert (settings.output / completed["id"] / "annotated.jpg").is_file()


def test_do_not_delete_when_label_removed_during_analysis(intake, settings, detector):
    settings.gmail.permanent_delete = True
    original_detect = detector.detect

    def changed_label(frame):
        intake.client.messages["message-one"]["labelIds"] = []
        return original_detect(frame)

    detector.detect = changed_label
    intake.poll_once()
    assert intake.client.deleted == []
    assert "no longer matches" in intake.snapshot()["error"]


def test_ftp_watcher_does_not_duplicate_gmail_processing(settings, service, images):
    settings.gmail.enabled = True
    settings.gmail_directory.mkdir()
    downloaded = settings.gmail_directory / "photo.jpg"
    downloaded.write_bytes(images[0].read_bytes())
    watcher = DirectoryWatcher(settings, service)
    watcher.notice(downloaded)
    assert watcher.pending == {}


def test_download_directory_symlink_cannot_write_outside_workspace(intake, settings, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    settings.gmail_directory.symlink_to(outside, target_is_directory=True)
    intake.poll_once()
    assert list(outside.iterdir()) == []
    assert "escapes" in intake.snapshot()["error"]


def test_google_client_paginates_by_label_and_refuses_system_labels():
    client = object.__new__(GmailClient)
    client.api = Mock()
    labels = client.api.users.return_value.labels.return_value
    labels.list.return_value.execute.return_value = {
        "labels": [
            {"name": "INBOX", "type": "system", "id": "INBOX"},
            {"name": "CameraUploads", "type": "user", "id": "label-camera"},
        ]
    }
    assert client.label_id("CameraUploads") == "label-camera"
    with pytest.raises(ValueError, match="dedicated"):
        client.label_id("INBOX")
    messages = client.api.users.return_value.messages.return_value
    messages.list.return_value.execute.side_effect = [
        {"messages": [{"id": "one"}], "nextPageToken": "page-two"},
        {"messages": [{"id": "two"}]},
    ]
    assert list(client.message_ids("label-camera", 1000)) == ["one", "two"]
    assert messages.list.call_args.kwargs["pageToken"] == "page-two"
    assert messages.list.call_args.kwargs["labelIds"] == ["label-camera"]


@pytest.mark.parametrize("after_ms, query", [(0, None), (1000, "after:1"), (5000, "after:4")])
def test_google_client_existing_mail_omits_zero_date_filter(after_ms, query):
    client = object.__new__(GmailClient)
    client.api = Mock()
    messages = client.api.users.return_value.messages.return_value
    messages.list.return_value.execute.return_value = {"messages": [{"id": "one"}]}
    assert list(client.message_ids("label-camera", after_ms)) == ["one"]
    assert messages.list.call_args.kwargs["q"] == query
