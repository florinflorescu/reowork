import base64
import hashlib
import logging
import os
import re
import threading
import time
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime
from email.header import decode_header, make_header
from email.utils import parseaddr
from pathlib import Path
from typing import Protocol

import httplib2
from google_auth_httplib2 import AuthorizedHttp
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from reowork.config import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, Settings
from reowork.files import durable_write, relative_path, sync_directory, workspace_path
from reowork.gmail_auth import load_credentials
from reowork.gmail_store import GmailStore
from reowork.pipeline import AnalysisService

logger = logging.getLogger(__name__)
MIME_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/x-msvideo": ".avi",
    "video/x-matroska": ".mkv",
    "video/webm": ".webm",
}


class Mailbox(Protocol):
    account: str

    def label_id(self, name: str) -> str: ...
    def message_ids(self, label: str, after_ms: int) -> Iterator[str]: ...
    def message(self, identity: str, *, metadata: bool = False) -> dict: ...
    def attachment(self, identity: str, attachment_id: str) -> dict: ...
    def delete(self, identity: str) -> None: ...


class GmailClient:
    def __init__(self, settings: Settings):
        http = AuthorizedHttp(load_credentials(settings), http=httplib2.Http(timeout=30))
        self.api = build("gmail", "v1", http=http, cache_discovery=False)
        self.account = (
            self.api.users().getProfile(userId="me").execute(num_retries=2)["emailAddress"]
        )

    def label_id(self, name: str) -> str:
        labels = (
            self.api.users().labels().list(userId="me").execute(num_retries=2).get("labels", [])
        )
        for label in labels:
            if label["name"] == name and label["type"] == "user":
                return label["id"]
        raise ValueError(
            f"Create a dedicated user Gmail label named {name!r}; system labels are refused"
        )

    def message_ids(self, label: str, after_ms: int) -> Iterator[str]:
        token = None
        while True:
            page = (
                self.api.users()
                .messages()
                .list(
                    userId="me",
                    labelIds=[label],
                    q=f"after:{max(1, after_ms // 1000 - 1)}" if after_ms > 0 else None,
                    maxResults=100,
                    pageToken=token,
                    includeSpamTrash=False,
                )
                .execute(num_retries=2)
            )
            yield from (item["id"] for item in page.get("messages", []))
            token = page.get("nextPageToken")
            if not token:
                break

    def message(self, identity: str, *, metadata: bool = False) -> dict:
        options = (
            {"format": "metadata", "metadataHeaders": ["From"]} if metadata else {"format": "full"}
        )
        return (
            self.api.users()
            .messages()
            .get(userId="me", id=identity, **options)
            .execute(num_retries=2)
        )

    def attachment(self, identity: str, attachment_id: str) -> dict:
        return (
            self.api.users()
            .messages()
            .attachments()
            .get(userId="me", messageId=identity, id=attachment_id)
            .execute(num_retries=2)
        )

    def delete(self, identity: str):
        try:
            self.api.users().messages().delete(userId="me", id=identity).execute(num_retries=2)
        except HttpError as exc:
            if exc.resp.status != 404:
                raise


def part_extension(part: dict) -> str:
    return Path(part.get("filename", "")).suffix.lower() or MIME_EXTENSIONS.get(
        part.get("mimeType"), ""
    )


def parts(payload: dict, key: str = "root") -> Iterator[tuple[str, dict]]:
    if payload.get("filename") or (
        payload.get("mimeType") in MIME_EXTENSIONS and payload.get("body")
    ):
        yield key, payload
    for index, part in enumerate(payload.get("parts", [])):
        yield from parts(part, f"{key}.{index}")


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


class GmailIntake:
    def __init__(self, settings: Settings, service: AnalysisService, client: Mailbox | None = None):
        self.settings = settings
        self.service = service
        self.client = client
        self.store = GmailStore(service.store)
        self.stopped = threading.Event()
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._loop, name="gmail-intake")
        self.state = "waiting"
        self.error: str | None = None
        self.last_checked: float | None = None
        self.started_ms = int(time.time() * 1000)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stopped.set()
        self.thread.join()

    def snapshot(self):
        with self.lock:
            return {
                "enabled": True,
                "state": self.state,
                "error": self.error,
                "last_checked": self.last_checked,
                "label": self.settings.gmail.label,
                "permanent_delete": self.settings.gmail.permanent_delete,
                "account": self.client.account if self.client else None,
                "messages": self.store.summary(self.client.account if self.client else None),
            }

    def _matches(self, message: dict, label: str, after_ms: int) -> bool:
        if label not in message.get("labelIds", []) or int(message["internalDate"]) < after_ms:
            return False
        if {"TRASH", "SPAM"} & set(message.get("labelIds", [])):
            return False
        if self.settings.gmail.sender:
            headers = message.get("payload", {}).get("headers", [])
            senders = [h["value"] for h in headers if h["name"].casefold() == "from"]
            if (
                len(senders) != 1
                or parseaddr(senders[0])[1].casefold() != self.settings.gmail.sender
            ):
                return False
        return True

    def poll_once(self):
        if self.client is None:
            self.client = GmailClient(self.settings)
        client = self.client
        label = client.label_id(self.settings.gmail.label)
        feed = hashlib.sha256(
            repr(
                (
                    client.account,
                    label,
                    self.settings.gmail.sender,
                    self.settings.gmail.process_existing,
                )
            ).encode()
        ).hexdigest()
        after_ms = self.store.start_time(
            feed, 0 if self.settings.gmail.process_existing else self.started_ms
        )
        candidates = []
        for identity in client.message_ids(label, after_ms):
            status = self.store.status(client.account, identity)
            if status == "skipped_videos" and not self.settings.analyze_videos:
                continue
            if status in {"deleted", "ignored"} or (
                status == "processed" and not self.settings.gmail.permanent_delete
            ):
                continue
            metadata = client.message(identity, metadata=True)
            if self._matches(metadata, label, after_ms):
                candidates.append((int(metadata["internalDate"]), identity))
        errors = []
        for _, identity in sorted(candidates):
            if self.stopped.is_set():
                break
            try:
                self._process(identity, label, after_ms)
            except Exception as exc:
                logger.exception("Gmail message %s failed; email retained", identity)
                self.store.message(
                    client.account, identity, "failed", f"{type(exc).__name__}: {exc}"
                )
                errors.append(f"{identity}: {type(exc).__name__}: {exc}")
        with self.lock:
            self.last_checked = time.time()
            self.error = "; ".join(errors) or None
            self.state = "error" if errors else "waiting"

    def _process(self, identity: str, label: str, after_ms: int):
        client = self.client
        if client is None:
            raise RuntimeError("Gmail is not connected")
        message = client.message(identity)
        if not self._matches(message, label, after_ms):
            return
        attachments = list(parts(message["payload"]))
        if not attachments:
            self.store.message(client.account, identity, "ignored", "No image/video attachments")
            return
        # Unknown attachments may contain data the user would lose by deleting the email.
        for _, part in attachments:
            extension = part_extension(part)
            if extension not in IMAGE_EXTENSIONS | VIDEO_EXTENSIONS:
                raise ValueError("Email contains unsupported attachments; it will not be deleted")
        self.store.message(client.account, identity, "processing")
        subject = next(
            (
                header["value"]
                for header in message["payload"].get("headers", [])
                if header["name"].casefold() == "subject"
            ),
            "",
        )
        subject = str(make_header(decode_header(subject)))
        camera_match = re.search(r"\[([^\[\]]+)\]", subject)
        camera = camera_match.group(1).strip() if camera_match else ""
        if not camera:
            camera = "Unknown"
            logger.warning("Gmail message %s has no bracketed camera name in its subject", identity)
        timestamp = (
            datetime.fromtimestamp(int(message["internalDate"]) / 1000, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
        records = []
        skipped_videos = False
        for key, part in attachments:
            if self.stopped.is_set():
                raise RuntimeError("Gmail intake stopped before all attachments were processed")
            if part_extension(part) in VIDEO_EXTENSIONS and not self.settings.analyze_videos:
                skipped_videos = True
                logger.info(
                    "Skipping video in Gmail message %s: video analysis disabled; email retained",
                    identity,
                )
                continue
            record = self._download_and_analyze(identity, key, part, message)
            records.append(record)
            result = self.service.store.get(record["job_id"])["result"]
            objects = result["tracks"] if result["kind"] == "video" else result["detections"]
            counts = Counter(item["label"] for item in objects)
            summary = "; ".join(f"{label}: {count}" for label, count in sorted(counts.items()))
            self.store.log_detection(
                client.account,
                identity,
                key,
                timestamp,
                camera,
                summary or "No objects detected above confidence threshold",
                record["path"],
            )
        if skipped_videos:
            self.store.message(
                client.account,
                identity,
                "skipped_videos",
                "Video analysis disabled; email retained",
            )
            return
        self.store.message(client.account, identity, "processed")
        if self.settings.gmail.permanent_delete:
            for record in records:
                if not self._verified(record, durable=True):
                    raise RuntimeError(
                        "Original or analysis artifact missing/changed; email retained"
                    )
            if not self._matches(client.message(identity, metadata=True), label, after_ms):
                raise RuntimeError("Email no longer matches the intake filter; email retained")
            if self.stopped.is_set():
                raise RuntimeError("Intake stopped before deletion; email retained")
            client.delete(identity)
            self.store.message(client.account, identity, "deleted")

    def _download_and_analyze(self, identity: str, key: str, part: dict, message: dict):
        client = self.client
        if client is None:
            raise RuntimeError("Gmail is not connected")
        existing = self.store.attachment(client.account, identity, key)
        if existing and self._verified(existing):
            return existing
        name = part.get("filename") or f"image{MIME_EXTENSIONS[part['mimeType']]}"
        name = re.sub(r"[^A-Za-z0-9._-]", "_", name.replace("\\", "/").split("/")[-1])[-100:]
        if not Path(name).suffix:
            name += MIME_EXTENSIONS[part["mimeType"]]
        sender = next(
            (
                parseaddr(h["value"])[1].casefold()
                for h in message["payload"].get("headers", [])
                if h["name"].casefold() == "from"
            ),
            "unknown",
        )
        account_folder = hashlib.sha256(client.account.encode()).hexdigest()[:16]
        sender_folder = hashlib.sha256(sender.encode()).hexdigest()[:16]
        prefix = hashlib.sha256(f"{identity}:{key}".encode()).hexdigest()[:24]
        folder = self.settings.gmail_directory / account_folder / sender_folder
        path = folder / f"{prefix}-{name}"
        resolved = folder.resolve()
        if not resolved.is_relative_to(self.settings.workspace) or resolved.is_relative_to(
            self.settings.output
        ):
            raise ValueError("Gmail download directory escapes the media workspace")
        folder.mkdir(parents=True, exist_ok=True)
        # Resolve before writing to reject symlinks escaping the configured workspace.
        workspace_path(self.settings, folder, directory=True)
        if path.is_symlink():
            raise ValueError("Gmail download target must not be a symlink")
        body = part.get("body", {})
        limit = self.settings.gmail.max_attachment_mb * 1024 * 1024
        if body.get("size", 0) > limit:
            raise ValueError("Attachment exceeds gmail.max_attachment_mb; email retained")
        if "attachmentId" in body:
            body = client.attachment(identity, body["attachmentId"])
        encoded = body.get("data", "")
        if not encoded or len(encoded) > (limit + 2) // 3 * 4:
            raise ValueError("Empty or oversized attachment; email retained")
        content = base64.b64decode(
            encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True
        )
        if len(content) > limit or (body.get("size") is not None and len(content) != body["size"]):
            raise ValueError("Incomplete or oversized attachment; email retained")
        durable_write(path, content)
        extension = path.suffix.lower()
        reference = (
            self.settings.reference_image if self.settings.reference_mode == "fixed" else None
        )
        kind = "video" if extension in VIDEO_EXTENSIONS else ("compare" if reference else "image")
        job = self.service.submit(kind, path, reference if kind == "compare" else None)
        self.service.wait(job["id"])
        sha = hashlib.sha256(content).hexdigest()
        self.store.save_attachment(
            client.account, identity, key, relative_path(self.settings, path), sha, job["id"]
        )
        return self.store.attachment(client.account, identity, key)

    def _verified(self, record: dict, *, durable: bool = False) -> bool:
        try:
            path = workspace_path(self.settings, record["path"])
            if digest(path) != record["sha256"]:
                return False
            job = self.service.store.get(record["job_id"])
            if job is None or job["status"] != "completed":
                return False
            directory = self.settings.output / job["id"]
            artifacts = [directory / name for name in job["result"]["artifacts"].values()]
            if not artifacts or not all(artifact.is_file() for artifact in artifacts):
                return False
            if durable:
                for item in [path, *artifacts]:
                    with item.open("r+b") as handle:
                        os.fsync(handle.fileno())
                sync_directory(directory)
            return True
        except (FileNotFoundError, ValueError):
            # Missing local output is recoverable while the original email is still present.
            return False

    def _loop(self):
        while not self.stopped.is_set():
            try:
                with self.lock:
                    self.state = "polling"
                self.poll_once()
            except Exception as exc:
                logger.exception("Gmail polling failed")
                with self.lock:
                    self.error = f"{type(exc).__name__}: {exc}"
                    self.state = "error"
                    self.last_checked = time.time()
                self.client = None
            self.stopped.wait(self.settings.gmail.poll_seconds)
