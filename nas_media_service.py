from datetime import date, datetime, time, timedelta
import hashlib
import logging
import os
from pathlib import Path
from pathlib import PurePosixPath
import sqlite3
from threading import Event, RLock, Thread
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo


MEDIA_TYPES = {
    ".jpg": ("image", "image/jpeg"), ".jpeg": ("image", "image/jpeg"),
    ".png": ("image", "image/png"), ".gif": ("image", "image/gif"),
    ".webp": ("image", "image/webp"), ".bmp": ("image", "image/bmp"),
    ".heic": ("image", "image/heic"), ".heif": ("image", "image/heif"),
    ".mp4": ("video", "video/mp4"), ".m4v": ("video", "video/mp4"),
    ".mkv": ("video", "video/x-matroska"), ".avi": ("video", "video/x-msvideo"),
    ".mov": ("video", "video/quicktime"), ".mpeg": ("video", "video/mpeg"),
    ".mpg": ("video", "video/mpeg"), ".ts": ("video", "video/mp2t"),
}


class _ScanCancelled(RuntimeError):
    pass


class NasMediaIndex:
    def __init__(self, root: Path, base_url: str, database: Path, timezone_name: str = "UTC"):
        self.root = Path(root).resolve()
        parsed = urlsplit(base_url)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError("NAS base URL must be an HTTP(S) directory URL without credentials, query or fragment.")
        self.base_url = base_url.rstrip("/") + "/"
        self.timezone = ZoneInfo(timezone_name)
        database = Path(database)
        database.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._scan_lock = RLock()
        self._refresh_lock = RLock()
        self._stop = Event()
        self._closed = False
        self._refresh_thread: Thread | None = None
        self._refresh_status = "idle"
        self._refresh_error: str | None = None
        self._refresh_result: dict | None = None
        self._database = database
        self._db = sqlite3.connect(database, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        try:
            mode = self._db.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if mode != "wal":
                raise RuntimeError("Media index requires SQLite WAL mode for background refresh.")
            with self._db:
                self._db.executescript("""
                    CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS media (
                        id TEXT PRIMARY KEY, relative_path TEXT UNIQUE NOT NULL,
                        name TEXT NOT NULL, name_key TEXT NOT NULL,
                        media_type TEXT NOT NULL, mime_type TEXT NOT NULL,
                        size INTEGER NOT NULL, modified_ns INTEGER NOT NULL,
                        modified_at REAL NOT NULL, created_at REAL
                    );
                    CREATE TABLE IF NOT EXISTS media_directories (
                        media_id TEXT NOT NULL, directory_key TEXT NOT NULL,
                        PRIMARY KEY (media_id, directory_key)
                    );
                    CREATE INDEX IF NOT EXISTS media_name ON media(name_key);
                    CREATE INDEX IF NOT EXISTS media_directory_name ON media_directories(directory_key, media_id);
                    CREATE INDEX IF NOT EXISTS media_modified ON media(modified_at);
                    CREATE INDEX IF NOT EXISTS media_created ON media(created_at);
                    CREATE INDEX IF NOT EXISTS media_type ON media(media_type);
                """)
                saved = self._db.execute("SELECT value FROM settings WHERE key='root'").fetchone()
                if saved and saved[0] != str(self.root):
                    raise ValueError("This database belongs to a different NAS root; use a separate database.")
                self._db.execute("INSERT OR IGNORE INTO settings VALUES ('root', ?)", (str(self.root),))
                directory_index_version = self._db.execute(
                    "SELECT value FROM settings WHERE key='directory_index_version'"
                ).fetchone()
                if directory_index_version is None:
                    for row in self._db.execute("SELECT id, relative_path FROM media"):
                        self._insert_directory_names(self._db, row["id"], row["relative_path"])
                    self._db.execute(
                        "INSERT INTO settings VALUES ('directory_index_version', '1')"
                    )
        except Exception:
            self._db.close()
            raise

    def close(self):
        with self._refresh_lock:
            self._closed = True
            self._stop.set()
            worker = self._refresh_thread
        if worker is not None:
            worker.join()
        with self._scan_lock, self._lock:
            self._db.close()

    def start_refresh(self) -> dict:
        """Start one background scan, or return the status of the running scan."""
        with self._refresh_lock:
            if self._closed:
                raise RuntimeError("Media index is closed.")
            if self._refresh_status != "running":
                self._refresh_status = "running"
                self._refresh_error = None
                self._refresh_result = None
                self._refresh_thread = Thread(target=self._refresh, daemon=True)
                self._refresh_thread.start()
            return self._refresh_context()

    def _refresh_context(self) -> dict:
        with self._refresh_lock:
            return {"refresh_status": self._refresh_status,
                    "refresh_error": self._refresh_error, "refresh_result": self._refresh_result}

    def _refresh(self):
        try:
            result = self.scan()
        except _ScanCancelled:
            logging.info("NAS media refresh cancelled during shutdown.")
            with self._refresh_lock:
                self._refresh_status = "cancelled"
        except Exception as error:
            logging.exception("NAS media background refresh failed; previous index is preserved.")
            with self._refresh_lock:
                self._refresh_error = str(error)
                self._refresh_status = "failed"
        else:
            with self._refresh_lock:
                self._refresh_result = result
                self._refresh_status = "completed"

    def _check_scan_cancelled(self):
        if self._stop.is_set():
            raise _ScanCancelled("Media index is shutting down.")

    @staticmethod
    def _insert_directory_names(db: sqlite3.Connection, media_id: str, relative_path: str):
        for directory_name in PurePosixPath(relative_path).parts[:-1]:
            db.execute(
                "INSERT OR IGNORE INTO media_directories VALUES (?, ?)",
                (media_id, directory_name.casefold()),
            )

    def context(self) -> dict:
        with self._lock:
            self._db.execute("BEGIN")
            try:
                count = self._db.execute("SELECT count(*) FROM media").fetchone()[0]
                scanned = self._db.execute("SELECT value FROM settings WHERE key='last_scan'").fetchone()
            finally:
                self._db.rollback()
        return {"now": datetime.now(self.timezone).isoformat(), "timezone": str(self.timezone),
                "indexed_count": count, "last_scan": scanned[0] if scanned else None,
                "index_ready": scanned is not None, **self._refresh_context(),
                "creation_time_note": "Filesystem birth time only; unavailable values are null. No EXIF is read."}

    def scan(self) -> dict:
        with self._scan_lock:
            self._check_scan_cancelled()
            db = sqlite3.connect(self._database)
            db.row_factory = sqlite3.Row
            try:
                with db:
                    return self._scan(db)
            finally:
                db.close()

    def _scan(self, db: sqlite3.Connection) -> dict:
        if not self.root.is_dir():
            raise ValueError("NAS root is unavailable or is not a directory; existing index is preserved.")
        db.execute("CREATE TEMP TABLE IF NOT EXISTS seen (id TEXT PRIMARY KEY)")
        db.execute("DELETE FROM seen")
        added = updated = unchanged = 0

        def fail(error):
            raise error

        for directory, directories, names in os.walk(self.root, followlinks=False, onerror=fail):
            self._check_scan_cancelled()
            directories[:] = [name for name in directories if not (Path(directory) / name).is_symlink()]
            for name in names:
                self._check_scan_cancelled()
                kind = MEDIA_TYPES.get(Path(name).suffix.lower())
                if kind is None:
                    continue
                path = Path(directory) / name
                if path.is_symlink() or not path.is_file():
                    continue
                if not path.resolve().is_relative_to(self.root):
                    raise ValueError("Media path escapes the configured NAS root.")
                stat = path.stat()
                relative = path.relative_to(self.root).as_posix()
                media_id = hashlib.sha256(relative.encode("utf-8")).hexdigest()
                created = getattr(stat, "st_birthtime", None)
                if created is None and os.name == "nt":
                    created = stat.st_ctime
                previous = db.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
                db.execute("INSERT INTO seen VALUES (?)", (media_id,))
                self._insert_directory_names(db, media_id, relative)
                if (previous and previous["modified_ns"] == stat.st_mtime_ns
                        and previous["size"] == stat.st_size and previous["created_at"] == created):
                    unchanged += 1
                    continue
                db.execute("""INSERT OR REPLACE INTO media VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                           (media_id, relative, name, name.casefold(), *kind, stat.st_size,
                            stat.st_mtime_ns, stat.st_mtime, created))
                if previous:
                    updated += 1
                else:
                    added += 1
        self._check_scan_cancelled()
        removed = db.execute("DELETE FROM media WHERE id NOT IN (SELECT id FROM seen)").rowcount
        db.execute("DELETE FROM media_directories WHERE media_id NOT IN (SELECT id FROM media)")
        db.execute("INSERT OR REPLACE INTO settings VALUES ('last_scan', ?)",
                   (datetime.now(self.timezone).isoformat(),))
        return {"added": added, "updated": updated, "unchanged": unchanged, "removed": removed}

    def _serialize(self, row) -> dict:
        item = dict(row)
        item.pop("name_key")
        item.pop("modified_ns")
        for field in ("created_at", "modified_at"):
            if item[field] is not None:
                item[field] = datetime.fromtimestamp(item[field], self.timezone).isoformat()
        item["url"] = self.base_url + quote(item["relative_path"], safe="/")
        return item

    def search(self, filename: str = "", media_type: str | None = None,
               start_date: str | None = None, end_date: str | None = None,
               date_field: str = "modified", sort_by: str = "name", descending: bool = False,
               limit: int = 50, offset: int = 0, directory_prefix: str = "") -> dict:
        if media_type not in {None, "image", "video"}:
            raise ValueError("media_type must be image or video.")
        if date_field not in {"created", "modified"} or sort_by not in {"name", "created", "modified"}:
            raise ValueError("Invalid date field or sort order.")
        if not 1 <= limit <= 200 or offset < 0:
            raise ValueError("limit must be 1-200 and offset must be non-negative.")
        start = date.fromisoformat(start_date) if start_date else None
        end = date.fromisoformat(end_date) if end_date else None
        if start and end and start > end:
            raise ValueError("start_date must not be after end_date.")
        clauses, values = [], []
        text_filters = []
        if filename:
            prefix = filename.casefold()
            text_filters.append("(name_key >= ? AND name_key < ?)")
            values.extend((prefix, prefix + "\U0010ffff"))
        if directory_prefix:
            prefix = directory_prefix.casefold()
            text_filters.append(
                "EXISTS (SELECT 1 FROM media_directories d WHERE d.media_id = media.id "
                "AND d.directory_key >= ? AND d.directory_key < ?)"
            )
            values.extend((prefix, prefix + "\U0010ffff"))
        if text_filters:
            clauses.append("(" + " OR ".join(text_filters) + ")")
        if media_type:
            clauses.append("media_type = ?")
            values.append(media_type)
        for boundary, operator in ((start, ">="), (end + timedelta(days=1) if end else None, "<")):
            if boundary:
                clauses.append(f"{date_field}_at {operator} ?")
                values.append(datetime.combine(boundary, time.min, self.timezone).timestamp())
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        order = "name_key" if sort_by == "name" else sort_by + "_at"
        direction = "DESC" if descending else "ASC"
        with self._lock:
            self._db.execute("BEGIN")
            try:
                scanned = self._db.execute("SELECT value FROM settings WHERE key='last_scan'").fetchone()
                if scanned is None:
                    raise ValueError("Media index is not ready. Check get_media_context for refresh status and errors.")
                total = self._db.execute("SELECT count(*) FROM media" + where, values).fetchone()[0]
                rows = self._db.execute(f"SELECT * FROM media{where} ORDER BY {order} {direction}, relative_path LIMIT ? OFFSET ?",
                                    [*values, limit, offset]).fetchall()
            finally:
                self._db.rollback()
        return {"items": [self._serialize(row) for row in rows], "total": total,
                "limit": limit, "offset": offset}

    def get(self, media_id: str) -> dict:
        with self._lock:
            row = self._db.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown media ID. Search the index first.")
        path = self.root / row["relative_path"]
        if not path.resolve().is_relative_to(self.root) or path.is_symlink() or not path.is_file():
            raise ValueError("Indexed media is no longer available safely under the NAS root; rescan.")
        return self._serialize(row)