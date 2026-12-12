import csv
import io

from reowork.files import durable_write
from reowork.store import Store


class GmailStore:
    def __init__(self, store: Store):
        self.store = store
        with store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS gmail_feeds (
                    feed TEXT PRIMARY KEY, started_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS gmail_messages (
                    account TEXT NOT NULL, message_id TEXT NOT NULL,
                    status TEXT NOT NULL, error TEXT,
                    PRIMARY KEY (account, message_id)
                );
                CREATE TABLE IF NOT EXISTS gmail_attachments (
                    account TEXT NOT NULL, message_id TEXT NOT NULL, part TEXT NOT NULL,
                    path TEXT NOT NULL, sha256 TEXT NOT NULL, job_id TEXT NOT NULL,
                    PRIMARY KEY (account, message_id, part)
                );
                CREATE TABLE IF NOT EXISTS gmail_detection_log (
                    account TEXT NOT NULL, message_id TEXT NOT NULL, part TEXT NOT NULL,
                    timestamp TEXT NOT NULL, camera TEXT NOT NULL, objects TEXT NOT NULL,
                    path TEXT NOT NULL,
                    PRIMARY KEY (account, message_id, part)
                );
            """)
        self.export_detection_log()

    def export_detection_log(self):
        with self.store.connection() as db:
            rows = db.execute(
                "SELECT timestamp,camera,objects,path,account,message_id,part "
                "FROM gmail_detection_log ORDER BY timestamp,account,message_id,part"
            ).fetchall()
        content = io.StringIO(newline="")
        writer = csv.writer(content)
        writer.writerow(["Timestamp", "Camera", "Objects", "File", "Account", "Message ID", "Part"])
        writer.writerows(rows)
        durable_write(
            self.store.output / "gmail-detections.csv", content.getvalue().encode("utf-8")
        )

    def log_detection(
        self,
        account: str,
        message_id: str,
        part: str,
        timestamp: str,
        camera: str,
        objects: str,
        path: str,
    ):
        with self.store.connection() as db:
            db.execute(
                "INSERT INTO gmail_detection_log VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(account,message_id,part) DO UPDATE SET "
                "timestamp=excluded.timestamp,camera=excluded.camera,"
                "objects=excluded.objects,path=excluded.path",
                (account, message_id, part, timestamp, camera, objects, path),
            )
        self.export_detection_log()

    def start_time(self, feed: str, initial_ms: int) -> int:
        with self.store.connection() as db:
            db.execute("INSERT OR IGNORE INTO gmail_feeds VALUES (?,?)", (feed, initial_ms))
            return db.execute(
                "SELECT started_ms FROM gmail_feeds WHERE feed=?", (feed,)
            ).fetchone()[0]

    def status(self, account: str, message_id: str) -> str | None:
        with self.store.connection() as db:
            row = db.execute(
                "SELECT status FROM gmail_messages WHERE account=? AND message_id=?",
                (account, message_id),
            ).fetchone()
        return row[0] if row else None

    def message(self, account: str, message_id: str, status: str, error: str | None = None):
        with self.store.connection() as db:
            db.execute(
                "INSERT INTO gmail_messages VALUES (?,?,?,?) "
                "ON CONFLICT(account,message_id) DO UPDATE SET status=excluded.status,"
                "error=excluded.error",
                (account, message_id, status, error),
            )

    def attachment(self, account: str, message_id: str, part: str):
        with self.store.connection() as db:
            row = db.execute(
                "SELECT * FROM gmail_attachments WHERE account=? AND message_id=? AND part=?",
                (account, message_id, part),
            ).fetchone()
        return dict(row) if row else None

    def save_attachment(
        self, account: str, message_id: str, part: str, path: str, sha256: str, job_id: str
    ):
        with self.store.connection() as db:
            db.execute(
                "INSERT OR REPLACE INTO gmail_attachments VALUES (?,?,?,?,?,?)",
                (account, message_id, part, path, sha256, job_id),
            )

    def summary(self, account: str | None):
        with self.store.connection() as db:
            return dict(
                db.execute(
                    "SELECT status,count(*) FROM gmail_messages WHERE account=? GROUP BY status",
                    (account,),
                ).fetchall()
            )
