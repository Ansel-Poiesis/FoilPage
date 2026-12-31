# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Persistent browser-download queue stored beside the media and ASR tables."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Iterable, Iterator

from .contracts import DownloadJob, DownloadOptions

DOWNLOAD_STATUSES = frozenset({
    "received", "resolving", "awaiting_browser", "downloading", "imported", "queued",
    "transcribing", "done", "failed", "cancelled",
})

_TRANSITIONS = {
    "received": frozenset({"resolving", "cancelled"}),
    "resolving": frozenset({"received", "downloading", "awaiting_browser", "failed", "cancelled"}),
    "awaiting_browser": frozenset({"received", "resolving", "imported", "failed", "cancelled"}),
    "downloading": frozenset({"received", "awaiting_browser", "imported", "failed", "cancelled"}),
    "imported": frozenset({"queued", "done", "failed", "cancelled"}),
    "queued": frozenset({"transcribing", "done", "failed", "cancelled"}),
    "transcribing": frozenset({"queued", "done", "failed", "cancelled"}),
    # A completed download can be deliberately promoted to transcription from
    # the desktop task view without fetching the media a second time.
    "done": frozenset({"queued"}),
    # A terminally failed browser task can still be completed out-of-band: the
    # original Chrome transfer may auto-resume and finish after every fallback
    # channel was exhausted. Its import resurrects the same task row.
    "failed": frozenset({"received", "cancelled", "imported", "awaiting_browser"}),
    "cancelled": frozenset({"received"}),
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS app_schema (
    component TEXT PRIMARY KEY,
    version   INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS download_jobs (
    id               TEXT PRIMARY KEY,
    url              TEXT NOT NULL,
    title            TEXT NOT NULL,
    source           TEXT NOT NULL,
    platform_hint    TEXT NOT NULL,
    requested_at     TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    options          TEXT NOT NULL,
    status           TEXT NOT NULL,
    progress         REAL NOT NULL DEFAULT 0,
    bytes_total      INTEGER,
    bytes_done       INTEGER NOT NULL DEFAULT 0,
    downloaded_path  TEXT,
    media_id         TEXT,
    job_id           TEXT,
    error            TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    attempts         INTEGER NOT NULL DEFAULT 0,
    cover_path       TEXT
);
CREATE INDEX IF NOT EXISTS idx_download_jobs_status_requested
    ON download_jobs(status, requested_at);
CREATE INDEX IF NOT EXISTS idx_download_jobs_requested_id
    ON download_jobs(requested_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_download_jobs_media_id
    ON download_jobs(media_id);
CREATE INDEX IF NOT EXISTS idx_download_jobs_job_id
    ON download_jobs(job_id);
CREATE INDEX IF NOT EXISTS idx_download_jobs_url
    ON download_jobs(url);
CREATE INDEX IF NOT EXISTS idx_download_jobs_url_req
    ON download_jobs(url, requested_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_download_jobs_status_updated
    ON download_jobs(status, updated_at);
CREATE TABLE IF NOT EXISTS download_requests (
    client_request_id TEXT PRIMARY KEY,
    download_id TEXT NOT NULL REFERENCES download_jobs(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_download_requests_download ON download_requests(download_id);
CREATE TABLE IF NOT EXISTS download_request_intents (
    client_request_id TEXT PRIMARY KEY REFERENCES download_requests(client_request_id) ON DELETE CASCADE,
    transcribe INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS download_request_variants (
    client_request_id TEXT PRIMARY KEY REFERENCES download_requests(client_request_id) ON DELETE CASCADE,
    variant TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cancelled_download_requests (
    client_request_id TEXT PRIMARY KEY
);
"""

SCHEMA_VERSION = 3


def download_variant(options: DownloadOptions) -> str:
    """A URL can represent several independent download outputs."""
    if options.get("gallery_images"):
        return "gallery"
    if options.get("audio_only"):
        return "audio-only"
    return options.get("quality") or "best-available"


class DownloadStoreError(RuntimeError):
    pass


class DownloadNotFoundError(DownloadStoreError):
    pass


class DownloadClaimBusy(DownloadStoreError):
    """The claim transaction could not acquire a SQLite lock."""


class DownloadStateError(DownloadStoreError):
    pass


class DownloadReceiptError(DownloadStateError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _safe_json_dict(raw: object, *, fallback: dict | None = None) -> dict | None:
    if not raw:
        return {} if fallback is not None else None
    try:
        parsed = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
    except (ValueError, TypeError):
        return {} if fallback is not None else None
    if isinstance(parsed, dict):
        return parsed
    return {} if fallback is not None else None


def _is_memory_db(db_path: str) -> bool:
    raw = str(db_path or "").strip()
    return raw in ("", ":memory:") or ":memory:" in raw or "mode=memory" in raw


_REQUIRED_TABLES = frozenset({
    "app_schema",
    "download_jobs",
    "download_requests",
    "download_request_intents",
    "download_request_variants",
    "cancelled_download_requests",
})
_REQUIRED_INDEXES = frozenset({
    "idx_download_jobs_status_requested",
    "idx_download_jobs_requested_id",
    "idx_download_jobs_media_id",
    "idx_download_jobs_job_id",
    "idx_download_jobs_url",
    "idx_download_jobs_url_req",
    "idx_download_jobs_status_updated",
    "idx_download_requests_download",
})
_REQUIRED_DOWNLOAD_COLUMNS = frozenset({
    "id", "url", "title", "source", "platform_hint", "requested_at", "updated_at",
    "options", "status", "progress", "bytes_total", "bytes_done", "downloaded_path",
    "media_id", "job_id", "error", "cancel_requested", "attempts", "cover_path",
})


class DownloadStore:
    def __init__(self, db_path: str = ":memory:", *, busy_timeout_ms: int = 5000) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        timeout_ms = max(0, int(busy_timeout_ms))
        self._conn = sqlite3.connect(
            db_path, check_same_thread=False, timeout=timeout_ms / 1000,
        )
        try:
            self._conn.row_factory = sqlite3.Row
            self._supported_schema_version()
            self._conn.execute("PRAGMA foreign_keys=ON")
            fk_row = self._conn.execute("PRAGMA foreign_keys").fetchone()
            if fk_row is None or int(fk_row[0]) != 1:
                raise DownloadStoreError("SQLite 外键约束未启用")
            self._enable_wal(timeout_ms)
            if not self._schema_is_current():
                self._migrate()
        except BaseException:
            self._conn.close()
            raise

    def _enable_wal(self, busy_timeout_ms: int) -> None:
        deadline = time.monotonic() + busy_timeout_ms / 1000
        try:
            while True:
                remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
                self._conn.execute(f"PRAGMA busy_timeout={remaining_ms}")
                try:
                    row = self._conn.execute("PRAGMA journal_mode=WAL").fetchone()
                    if not _is_memory_db(self.db_path):
                        mode = str(row[0]).lower() if row is not None else ""
                        if mode != "wal":
                            raise DownloadStoreError(f"SQLite WAL 模式未生效: {mode!r}")
                    self._conn.execute("PRAGMA synchronous=NORMAL")
                    self._conn.execute("PRAGMA temp_store=MEMORY")
                    return
                except sqlite3.OperationalError as exc:
                    code = getattr(exc, "sqlite_errorcode", None)
                    if not isinstance(code, int) or (code & 0xFF) not in (
                        sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED,
                    ):
                        raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise
                    time.sleep(min(0.01, remaining))
        finally:
            self._conn.execute(f"PRAGMA busy_timeout={busy_timeout_ms}")

    def _schema_is_current(self) -> bool:
        self._conn.execute("BEGIN")
        try:
            if self._supported_schema_version() != SCHEMA_VERSION:
                return False
            tables = {
                row[0] for row in self._conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if not (_REQUIRED_TABLES <= tables):
                return False
            columns = {
                row["name"] for row in self._conn.execute("PRAGMA table_info(download_jobs)")
            }
            if not (_REQUIRED_DOWNLOAD_COLUMNS <= columns):
                return False
            indexes = {
                row[0] for row in self._conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                )
            }
            if not (_REQUIRED_INDEXES <= indexes):
                return False
            trigger = self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='tombstone_deleted_download'"
            ).fetchone()
            return trigger is not None
        finally:
            self._conn.rollback()

    @contextmanager
    def _write_transaction(self) -> Iterator[None]:
        with self._lock:
            if self._conn.in_transaction:
                yield
                return
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                yield

    def _supported_schema_version(self) -> int:
        registered = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_schema'"
        ).fetchone()
        row = self._conn.execute(
            "SELECT version FROM app_schema WHERE component='downloads'"
        ).fetchone() if registered else None
        version = row["version"] if row else 0
        if version > SCHEMA_VERSION:
            raise DownloadStoreError(
                f"下载库版本 {version} 高于当前程序支持版本 {SCHEMA_VERSION}，请先升级应用"
            )
        return version

    def _migrate(self) -> None:
        """幂等迁移：登记/推进 download 组件版本。加列时在此按版本逐级
        ALTER（参照 media_store），保持桌面与 Worker 双进程同时开旧库安全。"""
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            current = self._supported_schema_version()
            for statement in _SCHEMA.split(";"):
                if statement.strip():
                    self._conn.execute(statement)
            # 新库（executescript 建表）已含 cover_path，旧库或缺失列库均补列。
            columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(download_jobs)").fetchall()
            }
            if "cover_path" not in columns:
                self._conn.execute("ALTER TABLE download_jobs ADD COLUMN cover_path TEXT")
            if current < 3:
                # Old download connections left receipts behind after deleting a
                # job. A surviving intent alone is also evidence of an accepted key.
                self._conn.execute("""
                    INSERT OR IGNORE INTO cancelled_download_requests(client_request_id)
                    SELECT r.client_request_id FROM download_requests r
                    WHERE NOT EXISTS (SELECT 1 FROM download_jobs j WHERE j.id=r.download_id)
                    UNION ALL
                    SELECT i.client_request_id FROM download_request_intents i
                    WHERE NOT EXISTS (SELECT 1 FROM download_requests r WHERE r.client_request_id=i.client_request_id)
                """)
                self._conn.execute("""
                    DELETE FROM download_requests WHERE NOT EXISTS
                    (SELECT 1 FROM download_jobs j WHERE j.id=download_requests.download_id)
                """)
                self._conn.execute("""
                    DELETE FROM download_request_intents WHERE NOT EXISTS
                    (SELECT 1 FROM download_requests r WHERE r.client_request_id=download_request_intents.client_request_id)
                """)
                self._conn.execute("""
                    CREATE TRIGGER IF NOT EXISTS tombstone_deleted_download BEFORE DELETE ON download_jobs
                    BEGIN
                        INSERT OR IGNORE INTO cancelled_download_requests(client_request_id)
                        SELECT client_request_id FROM download_requests WHERE download_id=OLD.id;
                    END
                """)
                self._conn.execute(
                    "INSERT INTO app_schema(component, version) VALUES ('downloads', ?) "
                    "ON CONFLICT(component) DO UPDATE SET version=excluded.version", (SCHEMA_VERSION,),
                )
            else:
                self._conn.execute("""
                    CREATE TRIGGER IF NOT EXISTS tombstone_deleted_download BEFORE DELETE ON download_jobs
                    BEGIN
                        INSERT OR IGNORE INTO cancelled_download_requests(client_request_id)
                        SELECT client_request_id FROM download_requests WHERE download_id=OLD.id;
                    END
                """)

    def create(
        self,
        url: str,
        title: str,
        platform_hint: str,
        options: DownloadOptions,
    ) -> DownloadJob:
        item, _ = self.create_or_replay(url, title, platform_hint, options)
        return item

    def create_or_replay(
        self, url: str, title: str, platform_hint: str, options: DownloadOptions,
    ) -> tuple[DownloadJob, bool]:
        """Return the durable task and whether this caller owns its first submission."""
        now = _now()
        desktop_pending = bool(options.get("desktop_page"))
        item: DownloadJob = {
            "id": uuid.uuid4().hex[:12],
            "url": url,
            "title": title.strip()[:240],
            "source": "browser",
            "platform_hint": platform_hint,
            "requested_at": now,
            "updated_at": now,
            "options": options,
            "status": "awaiting_browser" if desktop_pending else "received",
            "progress": 0.0,
            "bytes_total": None,
            "bytes_done": 0,
            "downloaded_path": None,
            "media_id": None,
            "job_id": None,
            "error": self.desktop_waiting() if desktop_pending else None,
            "cancel_requested": False,
            "attempts": 0,
            "cover_path": None,
        }
        self._validate(item)
        with self._lock, self._conn:
            request_id = options.get("client_request_id", "")
            if request_id:
                existing = self._begin_request(request_id, bool(options.get("transcribe_after_download")))
                if existing is not None:
                    if (url not in (existing["url"], existing["options"].get("desktop_page"))
                            or self.accepted_variant(request_id, existing) != download_variant(options)):
                        raise DownloadReceiptError("invalid_client_request_id", "提交凭据与原任务不一致")
                    return existing, False
            self._conn.execute(
                """
                INSERT INTO download_jobs
                  (id,url,title,source,platform_hint,requested_at,updated_at,options,
                   status,progress,bytes_total,bytes_done,downloaded_path,media_id,
                   job_id,error,cancel_requested,attempts,cover_path)
                VALUES
                  (:id,:url,:title,:source,:platform_hint,:requested_at,:updated_at,
                   :options,:status,:progress,:bytes_total,:bytes_done,:downloaded_path,
                   :media_id,:job_id,:error,:cancel_requested,:attempts,:cover_path)
                """,
                self._to_row(item),
            )
            if request_id:
                self._conn.execute("INSERT INTO download_requests VALUES (?,?)", (request_id, item["id"]))
                self._conn.execute("INSERT INTO download_request_intents VALUES (?,?)",
                                   (request_id, bool(options.get("transcribe_after_download"))))
        return item, True

    @staticmethod
    def desktop_waiting(attempts: int = 0) -> dict:
        return {"code": "desktop_pending", "message": "", "retryable": False,
                "diagnostic": {"dispatch_attempts": attempts}}

    def next_desktop_link(self) -> DownloadJob | None:
        """The same SQLite row owns the intent before and after browser handoff."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM download_jobs WHERE status='awaiting_browser' AND cancel_requested=0 "
                "AND json_extract(error, '$.code')='desktop_pending' ORDER BY updated_at,id LIMIT 1"
            ).fetchone()
            return self._from_row(row) if row else None

    def dispatch_desktop_link(self, download_id: str, page: str) -> DownloadJob:
        """Replace a share URL with its public detail page, retaining the original receipt."""
        with self._write_transaction():
            item = self._from_row(self._require(download_id))
            error = item.get("error") or {}
            if (item["status"] != "awaiting_browser" or item.get("cancel_requested")
                    or error.get("code") != "desktop_pending"):
                raise DownloadStateError("链接任务已更新")
            attempts = int(error["diagnostic"]["dispatch_attempts"])
            self._conn.execute(
                "UPDATE download_jobs SET url=?, error=?, updated_at=? WHERE id=? AND status='awaiting_browser'",
                (page, json.dumps(self.desktop_waiting(attempts + 1)), _now(), download_id),
            )
            return self._from_row(self._require(download_id))

    def get(self, download_id: str) -> DownloadJob | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM download_jobs WHERE id=?", (download_id,)
            ).fetchone()
            return self._from_row(row) if row else None

    def get_by_job_id(self, job_id: str) -> DownloadJob | None:
        """Indexed point lookup by linked transcription job_id."""
        if not job_id:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM download_jobs WHERE job_id=? ORDER BY requested_at DESC, id DESC LIMIT 1",
                (job_id,),
            ).fetchone()
            return self._from_row(row) if row else None

    def iter_by_statuses(
        self,
        statuses: Iterable[str],
        *,
        batch_size: int = 200,
    ) -> Iterator[DownloadJob]:
        """Keyset-paginated scan across all matching rows without a 500-row cap."""
        selected = tuple(dict.fromkeys(statuses))
        if any(status not in DOWNLOAD_STATUSES for status in selected):
            raise DownloadStateError("下载状态非法")
        if not selected:
            return
        size = max(1, int(batch_size))
        marks = ",".join("?" for _ in selected)
        last_key: tuple[str, str] | None = None
        while True:
            if last_key is None:
                sql = (
                    f"SELECT * FROM download_jobs WHERE status IN ({marks}) "
                    "ORDER BY requested_at DESC, id DESC LIMIT ?"
                )
                params: tuple[Any, ...] = (*selected, size)
            else:
                sql = (
                    f"SELECT * FROM download_jobs WHERE status IN ({marks}) "
                    "AND (requested_at < ? OR (requested_at = ? AND id < ?)) "
                    "ORDER BY requested_at DESC, id DESC LIMIT ?"
                )
                params = (*selected, last_key[0], last_key[0], last_key[1], size)
            with self._lock:
                rows = self._conn.execute(sql, params).fetchall()
            if not rows:
                break
            for row in rows:
                yield self._from_row(row)
            if len(rows) < size:
                break
            last_key = (rows[-1]["requested_at"], rows[-1]["id"])

    def list_all_by_statuses(self, statuses: Iterable[str]) -> list[DownloadJob]:
        """Return every row matching ``statuses`` without truncation."""
        return list(self.iter_by_statuses(statuses))

    def has_recent_vpn_failed(self, *, hours: int = 48) -> bool:
        """Lightweight indexed SQL check aligned with DownloadCoordinator.retry_vpn_blocked_tasks()."""
        cutoff_dt = datetime.now() - timedelta(hours=max(0.0, float(hours)))
        cutoff_iso = cutoff_dt.isoformat(timespec="seconds")
        # Space (' ') sorts before 'T' so cutoff with space is a safe index lower bound
        # for both space- and 'T'-separated timestamps; julianday() refines exact boundary.
        cutoff_bound = cutoff_iso.replace("T", " ")
        with self._lock:
            row = self._conn.execute(
                """
                SELECT 1 FROM download_jobs
                 WHERE status='failed'
                   AND requested_at >= ?
                   AND julianday(requested_at) >= julianday(?)
                   AND error IS NOT NULL
                   AND error LIKE '%vpn_tunnel%'
                   AND json_valid(error)
                   AND COALESCE(json_extract(error, '$.diagnostic.vpn_tunnel'), '') <> ''
                   AND (
                       NOT json_valid(options)
                       OR COALESCE(json_extract(options, '$.vpn_auto_retries'), 0) < 3
                   )
                 LIMIT 1
                """,
                (cutoff_bound, cutoff_iso),
            ).fetchone()
            return row is not None

    def count_by_status(self) -> dict[str, int]:
        """Exact per-status row counts without any UI row cap."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM download_jobs GROUP BY status"
            ).fetchall()
        return {row["status"]: int(row["cnt"]) for row in rows}

    def client_request_cancelled(self, request_id: str) -> bool:
        with self._lock:
            return self._conn.execute("SELECT 1 FROM cancelled_download_requests WHERE client_request_id=?", (request_id,)).fetchone() is not None

    def cancel_client_request(self, request_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("INSERT OR IGNORE INTO cancelled_download_requests VALUES (?)", (request_id,))

    def find_by_client_request_id(self, request_id: str) -> DownloadJob | None:
        """Resolve a durable submission receipt, including terminal tasks."""
        if not request_id:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT j.* FROM download_jobs j JOIN download_requests r ON r.download_id=j.id WHERE r.client_request_id=?",
                (request_id,),
            ).fetchone()
            return self._from_row(row) if row else None

    def accepted_transcription_intent(self, request_id: str, receipt: DownloadJob) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT transcribe FROM download_request_intents WHERE client_request_id=?", (request_id,),
            ).fetchone()
        # Older installations only stored the intent on the task.
        return bool(row["transcribe"]) if row else bool(receipt["options"].get("transcribe_after_download"))

    def accepted_variant(self, request_id: str, receipt: DownloadJob) -> str:
        """Only cross-variant receipts differ from the target file's format."""
        with self._lock:
            row = self._conn.execute(
                "SELECT variant FROM download_request_variants WHERE client_request_id=?", (request_id,)
            ).fetchone()
        return row["variant"] if row else download_variant(receipt["options"])

    def _begin_request(self, request_id: str, transcribe: bool) -> DownloadJob | None:
        # Serialize against cancellation, deletion and other submitters, including
        # those using a different connection to the shared library.
        if not self._conn.in_transaction:
            self._conn.execute("BEGIN IMMEDIATE")
        if self.client_request_cancelled(request_id):
            raise DownloadReceiptError("cancelled", "任务已取消")
        existing = self.find_by_client_request_id(request_id)
        if existing and self.accepted_transcription_intent(request_id, existing) != transcribe:
            raise DownloadReceiptError("invalid_client_request_id", "提交凭据与原任务不一致")
        return existing

    def remember_client_request(self, request_id: str, download_id: str, transcribe: bool, variant: str = "") -> None:
        if not request_id:
            return
        with self._lock, self._conn:
            self._bind_request(request_id, download_id, transcribe, variant)

    def _bind_request(self, request_id: str, download_id: str, transcribe: bool, variant: str) -> None:
        existing = self._begin_request(request_id, transcribe)
        if existing is not None:
            if existing["id"] != download_id or (variant and self.accepted_variant(request_id, existing) != variant):
                raise DownloadReceiptError("invalid_client_request_id", "提交凭据与原任务不一致")
            return
        target = self._from_row(self._require(download_id))
        self._conn.execute("INSERT INTO download_requests VALUES (?,?)", (request_id, download_id))
        self._conn.execute("INSERT INTO download_request_intents VALUES (?,?)", (request_id, transcribe))
        if variant and variant != download_variant(target["options"]):
            self._conn.execute("INSERT INTO download_request_variants VALUES (?,?)", (request_id, variant))

    def list(self, statuses: Iterable[str] | None = None, *, limit: int | None = 100, url: str | None = None) -> list[DownloadJob]:
        selected = tuple(dict.fromkeys(statuses or ()))
        if any(status not in DOWNLOAD_STATUSES for status in selected):
            raise DownloadStateError("下载状态非法")
        conditions = []
        parameters = []
        if selected:
            marks = ",".join("?" for _ in selected)
            conditions.append(f"status IN ({marks})")
            parameters.extend(selected)
        if url is not None:
            conditions.append("(url=? OR (platform_hint='douyin' AND json_extract(options,'$.desktop_page')=?))")
            parameters.extend((url, url))
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        if limit is not None:
            parameters.append(max(1, min(int(limit), 500)))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM download_jobs{where} ORDER BY requested_at DESC, id DESC"
                + (" LIMIT ?" if limit is not None else ""),
                parameters,
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def by_media(self, media_ids: Iterable[str]) -> dict[str, list[DownloadJob]]:
        ids = list(dict.fromkeys(media_ids))
        grouped: dict[str, list[DownloadJob]] = {}
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            marks = ",".join("?" for _ in batch)
            with self._lock:
                rows = self._conn.execute(
                    f"SELECT * FROM download_jobs WHERE media_id IN ({marks}) ORDER BY requested_at DESC, id DESC",
                    batch,
                ).fetchall()
            for row in rows:
                grouped.setdefault(row["media_id"], []).append(self._from_row(row))
        return grouped

    def active_paths(self) -> list[str]:
        with self._lock:
            return [row[0] for row in self._conn.execute(
                "SELECT downloaded_path FROM download_jobs WHERE downloaded_path IS NOT NULL "
                "AND status NOT IN ('done','cancelled','failed')"
            )]

    def expire_pending_batch(self, cutoff: str, error: dict) -> list[str]:
        # Read-only idle sweep. Recheck eligibility in the write statement
        # because Chrome may have resumed the transfer on another connection.
        # Before the first handoff an offline desktop link is a queued intent.
        # Existing browser transfers still use the configured wait deadline.
        range_upper: str | None = None
        if isinstance(cutoff, str):
            try:
                parsed = datetime.fromisoformat(cutoff.strip())
                if parsed.tzinfo is None:
                    # 'T' sorts after ' ', so updated_at < iso_t covers both 'T' and space formats
                    # while enabling idx_download_jobs_status_updated range pruning.
                    range_upper = parsed.isoformat()
            except ValueError:
                range_upper = None
        if range_upper is not None:
            eligible = ("status='awaiting_browser' AND updated_at < ? AND julianday(updated_at) < julianday(?) "
                        "AND NOT (coalesce(json_extract(error,'$.code'),'')='desktop_pending' "
                        "AND coalesce(json_extract(error,'$.diagnostic.dispatch_attempts'),0)=0)")
            cutoff_params: tuple[Any, ...] = (range_upper, cutoff)
        else:
            eligible = ("status='awaiting_browser' AND julianday(updated_at) < julianday(?) "
                        "AND NOT (coalesce(json_extract(error,'$.code'),'')='desktop_pending' "
                        "AND coalesce(json_extract(error,'$.diagnostic.dispatch_attempts'),0)=0)")
            cutoff_params = (cutoff,)
        with self._lock:
            ids = [row[0] for row in self._conn.execute(
                f"SELECT id FROM download_jobs WHERE {eligible} ORDER BY updated_at,id LIMIT 500",
                cutoff_params,
            )]
            if not ids:
                return []
            marks = ",".join("?" for _ in ids)
            with self._conn:
                return [row[0] for row in self._conn.execute(
                    "UPDATE download_jobs SET status='failed', cancel_requested=0, updated_at=?, error=? "
                    f"WHERE {eligible} AND id IN ({marks}) RETURNING id",
                    (_now(), json.dumps(error, ensure_ascii=False), *cutoff_params, *ids),
                )]

    def recovery_candidates(self) -> list[DownloadJob]:
        """Find missing ASR links in the controller's shared database, without a UI limit."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT d.* FROM download_jobs AS d
                  LEFT JOIN jobs AS j ON j.id=d.job_id
                 WHERE d.status IN ('imported', 'queued', 'transcribing', 'done')
                   AND j.id IS NULL
                 ORDER BY d.requested_at, d.id
                """
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def claim_next(self) -> DownloadJob | None:
        with self._lock:
            # Read-only fast-check avoids acquiring an idle BEGIN IMMEDIATE write lock.
            if self._conn.execute(
                "SELECT 1 FROM download_jobs WHERE status='received' AND cancel_requested=0 LIMIT 1"
            ).fetchone() is None:
                return None
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                row = self._conn.execute(
                    "SELECT id FROM download_jobs WHERE status='received' AND cancel_requested=0 ORDER BY requested_at,id LIMIT 1"
                ).fetchone()
                if row is None:
                    self._conn.execute("COMMIT")
                    return None
                self._conn.execute(
                    "UPDATE download_jobs SET status='resolving', attempts=attempts+1, updated_at=? WHERE id=? AND status='received'",
                    (_now(), row["id"]),
                )
                claimed = self._require(row["id"])
                self._conn.execute("COMMIT")
                return self._from_row(claimed)
            except Exception as exc:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                if isinstance(exc, sqlite3.OperationalError) and (getattr(exc, "sqlite_errorcode", 0) & 255) in (
                    sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED,
                ):
                    raise DownloadClaimBusy(str(exc)) from exc
                raise

    def transition(self, download_id: str, status: str, *, expected_status: str | None = None,
                   **changes: Any) -> DownloadJob:
        if status not in DOWNLOAD_STATUSES:
            raise DownloadStateError(f"下载状态非法: {status}")
        allowed_fields = {
            "progress", "bytes_total", "bytes_done", "downloaded_path",
            "media_id", "job_id", "error", "cancel_requested", "options",
            "cover_path",
        }
        unknown = set(changes) - allowed_fields
        if unknown:
            raise DownloadStoreError(f"下载更新字段非法: {sorted(unknown)}")
        with self._write_transaction():
            current = self._from_row(self._require(download_id))
            previous_status = current["status"]
            if expected_status is not None and previous_status != expected_status:
                raise DownloadStateError("下载状态已改变")
            if status != previous_status and status not in _TRANSITIONS[previous_status]:
                raise DownloadStateError(f"非法下载状态转换: {previous_status} -> {status}")
            current.update(changes)
            current["status"] = status
            current["updated_at"] = _now()
            self._validate(current)
            row = self._to_row(current)
            row["previous_status"] = previous_status
            cursor = self._conn.execute(
                """
                UPDATE download_jobs SET status=:status,updated_at=:updated_at,options=:options,
                  progress=:progress,bytes_total=:bytes_total,bytes_done=:bytes_done,
                  downloaded_path=:downloaded_path,media_id=:media_id,job_id=:job_id,
                  error=:error,cancel_requested=:cancel_requested,cover_path=:cover_path
                  WHERE id=:id AND status=:previous_status
                """,
                row,
            )
            if cursor.rowcount != 1:
                raise DownloadStateError("下载状态已改变")
            return current

    def resolve_failed_transcription(self, download_id: str, job_id: str, source: str,
                                     media_id: str, replacement: dict | None, *, expected_hash: str) -> None:
        """Keep the same file and receipt. Move the link and archive the failed attempt atomically."""
        from engine.queue_store import QueueStore

        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            item = self._from_row(self._require(download_id))
            if (item["status"] not in ("failed", "queued", "transcribing", "done")
                    or item.get("job_id") != job_id or item.get("media_id") != media_id
                    or item.get("downloaded_path") != source
                    or self._conn.execute(
                        "SELECT 1 FROM jobs WHERE source_path=? AND status IN ('queued','running','retryable')",
                        (source,),
                    ).fetchone()):
                raise DownloadStateError("任务状态已改变，请刷新后重试")
            changed = self._conn.execute(
                """UPDATE jobs SET archived=1 WHERE id=? AND status='failed' AND archived=0
                   AND source_path=? AND COALESCE(raw_path,'')='' AND COALESCE(final_path,'')=''
                   AND NOT EXISTS (SELECT 1 FROM manifests WHERE job_id=jobs.id)
                   AND EXISTS (SELECT 1 FROM media WHERE id=? AND source_path=jobs.source_path AND content_sha256=?)""",
                (job_id, source, media_id, expected_hash),
            )
            if changed.rowcount != 1:
                raise DownloadStateError("该任务不能仅保留下载或重试转写")
            if replacement is not None:
                if replacement.get("source_path") != source or replacement.get("body_enabled_override") is not False:
                    raise DownloadStateError("仅支持从已保存的文件重试转写")
                QueueStore._insert_queued(self._conn, replacement)
            self._conn.execute(
                "INSERT OR IGNORE INTO download_request_intents "
                "SELECT client_request_id,? FROM download_requests WHERE download_id=?",
                (bool(item["options"].get("transcribe_after_download")), download_id),
            )
            options = dict(item["options"], transcribe_after_download=replacement is not None)
            self._conn.execute(
                """UPDATE download_jobs SET status=?, job_id=?, options=?, error=NULL,
                   updated_at=?, progress=1, cancel_requested=0 WHERE id=?""",
                ("queued" if replacement else "done", replacement["id"] if replacement else None,
                 json.dumps(options, ensure_ascii=False), _now(), download_id),
            )

    def promote_transcription(self, download_id: str, *, request_id: str = "", variant: str = "") -> DownloadJob:
        """Keep worker progress when a second click upgrades a live task."""
        with self._write_transaction():
            if request_id:
                self._bind_request(request_id, download_id, True, variant)
            current = self._from_row(self._require(download_id))
            # Preserve the original click for pre-upgrade receipts too.
            self._conn.execute(
                "INSERT OR IGNORE INTO download_request_intents "
                "SELECT client_request_id,? FROM download_requests WHERE download_id=?",
                (bool(current["options"].get("transcribe_after_download")), download_id),
            )
            return self.transition(
                download_id,
                current["status"],
                expected_status=current["status"],
                options={**current["options"], "transcribe_after_download": True},
            )

    def request_cancel(self, download_id: str) -> DownloadJob:
        with self._write_transaction():
            current = self._from_row(self._require(download_id))
            if current["status"] in ("done", "failed", "cancelled"):
                return current
            # Browser handoff has no worker loop left to observe cancel_requested;
            # transition it immediately so an interrupted Chrome download cannot
            # leave the task permanently stuck in awaiting_browser.
            if current["status"] in ("received", "imported", "queued", "awaiting_browser"):
                return self.transition(
                    download_id, "cancelled", expected_status=current["status"], cancel_requested=False,
                )
            return self.transition(
                download_id, current["status"], expected_status=current["status"], cancel_requested=True,
            )

    def retry(self, download_id: str) -> DownloadJob:
        with self._write_transaction():
            current = self._from_row(self._require(download_id))
            error = current.get("error") or {}
            if current.get("job_id") and current.get("downloaded_path"):
                raise DownloadStateError("下载已完成，请从原文件重试转写")
            if current["status"] != "failed" or not error.get("retryable"):
                raise DownloadStateError("只有可重试的失败下载才能重试")
            return self.transition(
                download_id, "received", expected_status="failed", progress=0.0, bytes_total=None,
                bytes_done=0, downloaded_path=None, media_id=None, job_id=None,
                error=None, cancel_requested=False, cover_path=None,
            )

    def delete(self, download_id: str, *, force: bool = False) -> bool:
        """Remove a browser task record; never deletes a downloaded file.

        Without ``force`` only terminal rows can be deleted. With ``force`` any
        row is removed immediately; the download coordinator sees the missing
        row as a cancellation and stops the active download at its next check.
        """
        with self._write_transaction():
            current = self._from_row(self._require(download_id))
            if not force and current["status"] not in ("done", "failed", "cancelled"):
                raise DownloadStateError("运行中的下载请先取消后再删除")
            return self._conn.execute(
                "DELETE FROM download_jobs WHERE id=?", (download_id,)
            ).rowcount == 1

    def is_cancel_requested(self, download_id: str) -> bool:
        current = self.get(download_id)
        if current is None:
            # 行已被强制删除：视为已取消，让下载协调器尽快停止。
            return True
        return bool(current.get("cancel_requested"))

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _require(self, download_id: str) -> sqlite3.Row:
        row = self._conn.execute(
            "SELECT * FROM download_jobs WHERE id=?", (download_id,)
        ).fetchone()
        if row is None:
            raise DownloadNotFoundError(download_id)
        return row

    @staticmethod
    def _validate(item: DownloadJob) -> None:
        if item["status"] not in DOWNLOAD_STATUSES:
            raise DownloadStateError("下载状态非法")
        if not 0.0 <= float(item["progress"]) <= 1.0:
            raise DownloadStoreError("progress 必须在 0 到 1 之间")
        if not item["url"].strip() or item["source"] != "browser":
            raise DownloadStoreError("下载任务字段非法")

    @staticmethod
    def _to_row(item: DownloadJob) -> dict[str, Any]:
        row = dict(item)
        row["options"] = json.dumps(item["options"], ensure_ascii=False)
        row["error"] = json.dumps(item.get("error"), ensure_ascii=False) if item.get("error") else None
        row["cancel_requested"] = int(bool(item.get("cancel_requested")))
        return row

    @staticmethod
    def _from_row(row: sqlite3.Row) -> DownloadJob:
        return {
            "id": row["id"], "url": row["url"], "title": row["title"],
            "source": row["source"], "platform_hint": row["platform_hint"],
            "requested_at": row["requested_at"], "updated_at": row["updated_at"],
            "options": _safe_json_dict(row["options"], fallback={}), "status": row["status"],
            "progress": float(row["progress"]), "bytes_total": row["bytes_total"],
            "bytes_done": int(row["bytes_done"]), "downloaded_path": row["downloaded_path"],
            "media_id": row["media_id"], "job_id": row["job_id"],
            "error": _safe_json_dict(row["error"]),
            "cancel_requested": bool(row["cancel_requested"]),
            "attempts": int(row["attempts"]),
            "cover_path": row["cover_path"],
        }
