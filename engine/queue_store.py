# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""SQLite-backed job queue with explicit transitions and worker leases."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, ContextManager, Iterable, Iterator, Optional

from . import validate
from .contracts import Job, Manifest
from .usage import is_credit_amount

SCHEMA_VERSION = 11

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id               TEXT PRIMARY KEY,
    source_path      TEXT NOT NULL,
    output_dir       TEXT NOT NULL,
    status           TEXT NOT NULL,
    whisper_model    TEXT NOT NULL,
    device           TEXT NOT NULL,
    language         TEXT NOT NULL,
    content_mode     TEXT NOT NULL,
    progress         REAL NOT NULL DEFAULT 0,
    source_title     TEXT,
    result_category  TEXT NOT NULL DEFAULT '未分类',
    error            TEXT,
    raw_path         TEXT,
    final_path       TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    worker_id        TEXT,
    claimed_at       TEXT,
    heartbeat_at     TEXT,
    attempts         INTEGER NOT NULL DEFAULT 0,
    max_attempts     INTEGER NOT NULL DEFAULT 3,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    epoch            INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_jobs_status_created
    ON jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_created_id
    ON jobs(created_at, id);
CREATE INDEX IF NOT EXISTS idx_jobs_source_status
    ON jobs(source_path, status);
CREATE INDEX IF NOT EXISTS idx_jobs_active_status
    ON jobs(status, created_at) WHERE status IN ('queued', 'running', 'retryable');

CREATE TABLE IF NOT EXISTS manifests (
    job_id         TEXT PRIMARY KEY,
    source_path    TEXT NOT NULL,
    source_sha256  TEXT,
    backend        TEXT NOT NULL,
    model          TEXT NOT NULL,
    language       TEXT NOT NULL,
    duration_sec   REAL NOT NULL,
    raw_path       TEXT NOT NULL,
    final_path     TEXT NOT NULL,
    content_mode   TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    metadata_json  TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (job_id) REFERENCES jobs(id)
);
"""

_MIGRATION_COLUMNS = {
    "progress": "REAL NOT NULL DEFAULT 0",
    "source_title": "TEXT",
    "result_category": "TEXT NOT NULL DEFAULT '未分类'",
    "worker_id": "TEXT",
    "claimed_at": "TEXT",
    "heartbeat_at": "TEXT",
    "attempts": "INTEGER NOT NULL DEFAULT 0",
    "max_attempts": "INTEGER NOT NULL DEFAULT 3",
    "cancel_requested": "INTEGER NOT NULL DEFAULT 0",
    "archived": "INTEGER NOT NULL DEFAULT 0",
    "tags": "TEXT NOT NULL DEFAULT '[]'",
    "stage_metadata_json": "TEXT NOT NULL DEFAULT '{}'",
    # TASK-8.24：重新转写按单任务覆盖 Agent 整理开关（None=沿用全局设置）。
    "body_enabled_override": "INTEGER",
    # 2026-11-02：重新转写可按单任务覆盖整理力度（None=沿用全局设置）。
    "agent_level_override": "TEXT",
    # BE-09：单调租约代次，防止假死旧 Worker 覆盖新接管任务的状态与产物。
    "epoch": "INTEGER NOT NULL DEFAULT 0",
}


# A user_version value alone cannot prove that a partially migrated or shared
# database is ready. Match every queue-owned column and constraint before using
# the read-only startup path; unrelated MediaStore tables are not queue schema.
_SCHEMA_COLUMNS = {
    "jobs": {
        "id": ("TEXT", 0, None, 1),
        **{name: ("TEXT", 1, None, 0) for name in (
            "source_path", "output_dir", "status", "whisper_model", "device",
            "language", "content_mode", "created_at", "updated_at",
        )},
        **{name: ("TEXT", 0, None, 0) for name in ("error", "raw_path", "final_path")},
    },
    "manifests": {
        "job_id": ("TEXT", 0, None, 1),
        **{name: ("TEXT", 1, None, 0) for name in (
            "source_path", "backend", "model", "language", "raw_path", "final_path",
            "content_mode", "prompt_version", "created_at",
        )},
        "source_sha256": ("TEXT", 0, None, 0),
        "duration_sec": ("REAL", 1, None, 0),
        "metadata_json": ("TEXT", 1, "'{}'", 0),
    },
}
for _name, _definition in _MIGRATION_COLUMNS.items():
    _declaration, _, _default = _definition.partition(" DEFAULT ")
    _SCHEMA_COLUMNS["jobs"][_name] = (
        _declaration.split()[0], int("NOT NULL" in _declaration), _default or None, 0,
    )


# Persist only documented result metadata, never arbitrary settings/provider payloads.
_STAGE_STRING_FIELDS = frozenset({"body_status", "title_status", "original_source_title",
    "optimized_source_title", "body_billing_mode", "title_billing_mode",
    "body_error_code", "title_error_code", "body_error", "title_error"})
_STAGE_BOOL_FIELDS = frozenset({"body_enabled_snapshot", "title_enabled_snapshot",
    # 积分耗尽标记：呈现层据此显示"请充值"而不是笼统的"处理失败"。
    "body_quota_exceeded", "title_quota_exceeded"})
_STAGE_INT_FIELDS = frozenset({"body_request_count", "title_request_count"})
_STAGE_CREDIT_FIELDS = frozenset({"body_usage_units", "title_usage_units"})
_STAGE_FIELDS = _STAGE_STRING_FIELDS | _STAGE_BOOL_FIELDS | _STAGE_INT_FIELDS | _STAGE_CREDIT_FIELDS


def _stage_metadata(value: dict, *, strict: bool = False) -> dict:
    output = {}
    for key in _STAGE_FIELDS & value.keys():
        item = value[key]
        valid = (isinstance(item, str) if key in _STAGE_STRING_FIELDS else
                 isinstance(item, bool) if key in _STAGE_BOOL_FIELDS else
                 is_credit_amount(item) if key in _STAGE_CREDIT_FIELDS else
                 isinstance(item, int) and not isinstance(item, bool) and item >= 0)
        if valid and key.endswith("_status"):
            valid = item in {"disabled", "pending", "running", "done", "skipped", "failed", "cancelled"}
        if valid and key.endswith("_billing_mode"):
            valid = item in {"byok", "hosted", "none"}
        if valid:
            output[key] = item
        elif strict:
            raise validate.ContractValidationError(f"AI 阶段 {key} 元数据非法")
    return output


_MANIFEST_STRING_FIELDS = frozenset({
    "source_title", "original_source_title", "segments_path", "subtitle_anchor_path", "agent_profile",
    "agent_model", "agent_status", "agent_prompt_version", "agent_editing_level",
    "agent_fidelity_fallback_reason",
    "title_status", "title_skill_version", "title_model", "title_error",
    # TASK-8.24 文章翻译：状态/方向/语言与产物路径。
    "translation_status", "translation_direction", "translation_lang", "translation_source_tab",
    "translation_path", "translation_segments_path", "translation_error",
    "translation_run_id", "translation_source_revision", "translation_prompt_version",
    "distill_status", "distill_mode", "distill_target_chars", "distill_profile",
    "distill_path", "distill_run_id", "distill_source_tab", "distill_source_revision",
    "distill_prompt_version", "distill_error", "distill_instruction", "distill_created_at",
    "verify_status", "verify_verdict", "verify_summary", "verify_model",
    "verify_checked_at", "verify_prompt_version", "verify_error",
})
# 保真降级只记录固定分类（编造数字 / 成稿过短），不接受任意文本。
_FIDELITY_FALLBACK_REASONS = frozenset({"", "numbers", "short", "numbers+short"})
_MANIFEST_BOOL_FIELDS = frozenset({
    "agent_vision_used", "agent_calibration_used", "agent_fidelity_fallback",
    "subtitle_anchor_used", "verify_vision_used",
    "text_outputs_cleared",
    "asr_low_confidence",
})
# 无效转写检测（1.3.12）：转写置信度指标（None 表示引擎未提供）。
_MANIFEST_FLOAT_FIELDS = frozenset({
    "asr_avg_logprob", "asr_no_speech_prob",
})
_MANIFEST_INT_FIELDS = frozenset({
    "agent_vision_frames", "agent_vision_notes_count", "agent_doubts_resolved",
    "speaker_count", "verify_vision_frames",
    "distill_actual_chars", "verify_score", "verify_auto_fixed_count", "open_count",
})
_MANIFEST_METADATA_FIELDS = (
    _MANIFEST_STRING_FIELDS | _MANIFEST_BOOL_FIELDS | _MANIFEST_INT_FIELDS |
    frozenset({"agent_tags", "distill_versions", "verify_issues"}) |
    _MANIFEST_FLOAT_FIELDS
)


def _valid_verify_issues(items: object) -> bool:
    if not isinstance(items, list) or len(items) > 16:
        return False
    for entry in items:
        if not isinstance(entry, dict):
            return False
        for key in ("severity", "category", "timestamp", "quote", "replacement", "issue", "suggestion"):
            if key in entry and not isinstance(entry[key], str):
                return False
    return True


def _valid_distill_versions(items: object) -> bool:
    if not isinstance(items, list) or len(items) > 16:
        return False
    for entry in items:
        if not isinstance(entry, dict):
            return False
        if not isinstance(entry.get("run_id"), str) or not isinstance(entry.get("path"), str):
            return False
        for key in ("mode", "profile", "instruction", "source_tab", "created_at"):
            if key in entry and not isinstance(entry[key], str):
                return False
        for key in ("target_chars", "actual_chars"):
            if key in entry and (not isinstance(entry[key], int) or isinstance(entry[key], bool) or entry[key] < 0):
                return False
    return True


def _manifest_metadata(value: dict, *, strict: bool = False) -> dict:
    metadata = _stage_metadata(value, strict=strict)
    for key in _MANIFEST_METADATA_FIELDS:
        if key not in value:
            continue
        item = value[key]
        if key in _MANIFEST_STRING_FIELDS:
            valid = isinstance(item, str) and (
                key != "agent_fidelity_fallback_reason" or item in _FIDELITY_FALLBACK_REASONS)
        elif key in _MANIFEST_BOOL_FIELDS:
            valid = isinstance(item, bool)
        elif key in _MANIFEST_FLOAT_FIELDS:
            valid = (
                item is None
                or (isinstance(item, (int, float)) and not isinstance(item, bool))
            )
        elif key in _MANIFEST_INT_FIELDS:
            valid = isinstance(item, int) and not isinstance(item, bool) and item >= 0
        elif key == "distill_versions":
            valid = _valid_distill_versions(item)
        elif key == "verify_issues":
            valid = _valid_verify_issues(item)
        else:
            valid = isinstance(item, list) and all(isinstance(tag, str) for tag in item)
        if valid:
            metadata[key] = item
        elif strict:
            raise validate.ContractValidationError(f"Manifest.{key} 元数据类型非法")
    return metadata

# A waiting job still owns its input and can be cancelled just like other queued work.
_WAITING_MODEL = "CASE WHEN json_valid(error) THEN COALESCE(json_extract(error,'$.code')='model_missing',0) ELSE 0 END"

# Independent verification updates the manifest after the job is complete.
# Read only its status, in the same snapshot as the task. Older or malformed
# metadata must not hide the job or leak verification notes into list rows.
_JOB_SELECT = """
    SELECT j.*, CASE WHEN json_valid(m.metadata_json)
        THEN json_extract(m.metadata_json, '$.verify_status') END AS verify_status
    FROM jobs AS j LEFT JOIN manifests AS m ON m.job_id = j.id
"""

_UPDATE_TRANSITIONS = {
    "queued": frozenset({"cancelled"}),
    "running": frozenset({"retryable", "failed", "cancelled"}),
    "retryable": frozenset({"failed", "cancelled"}),
    "failed": frozenset(),
    "cancelled": frozenset(),
    "done": frozenset(),
}


class QueueStoreError(RuntimeError):
    pass


class JobNotFoundError(QueueStoreError):
    pass


class QueueStateError(QueueStoreError):
    pass


class CancellationRequestedError(QueueStateError):
    pass


class LeaseLostError(QueueStoreError):
    pass


def _is_memory_db(db_path: str) -> bool:
    raw = str(db_path or "").strip()
    return raw in ("", ":memory:") or ":memory:" in raw or "mode=memory" in raw


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _error_json(error: Optional[dict]) -> Optional[str]:
    return json.dumps(error, ensure_ascii=False) if error else None


def _safe_json_dict(raw: object) -> Optional[dict]:
    if not raw:
        return None
    try:
        parsed = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _safe_json_tags(raw: object) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
    except (ValueError, TypeError):
        return []
    return [tag for tag in parsed if isinstance(tag, str)] if isinstance(parsed, list) else []


def _source_paths_equivalent(first: str, second: str) -> bool:
    if first == second:
        return True
    try:
        # Windows resolves 8.3 names, case and reparse aliases to the same
        # canonical path. Different files remain different even if names match.
        return Path(first).resolve() == Path(second).resolve()
    except (OSError, RuntimeError, ValueError):
        # A path that cannot be resolved must never bypass source ownership.
        return False


class QueueStore:
    def __init__(self, db_path: str = ":memory:", *, busy_timeout_ms: int = 5000):
        if db_path != ":memory:" and not str(db_path).startswith("file:"):
            db_path = str(Path(db_path).expanduser().resolve())
        self.db_path = db_path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            db_path,
            check_same_thread=False,
            timeout=max(busy_timeout_ms, 0) / 1000,
        )
        try:
            self._conn.row_factory = sqlite3.Row
            # Refuse a newer database before WAL or schema writes. An older
            # application cannot safely migrate it back to its own version.
            self._supported_schema_version()
            self._conn.execute("PRAGMA foreign_keys=ON")
            fk_row = self._conn.execute("PRAGMA foreign_keys").fetchone()
            if fk_row is None or int(fk_row[0]) != 1:
                raise QueueStoreError("SQLite 外键约束未启用")
            self._enable_wal(max(0, int(busy_timeout_ms)))
            # Complete databases are common to desktop/worker/Agent connections.
            # Opening one must not contend with real queue writers just to stamp
            # the same version again. Old/incomplete databases still take the
            # original serialized, idempotent migration path.
            if not self._schema_is_current():
                self._conn.executescript(_SCHEMA)
                self._migrate()
        except BaseException:
            self._conn.close()
            raise

    def _enable_wal(self, busy_timeout_ms: int) -> None:
        # SQLite can reject a concurrent journal-mode conversion immediately,
        # without invoking its busy handler. Retry only that lock race, sharing
        # one budget with SQLite's own waits rather than adding a full timeout
        # to every attempt.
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
                            raise QueueStoreError(f"SQLite WAL 模式未生效: {mode!r}")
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
            # Subsequent schema/queue transactions keep the caller's timeout.
            self._conn.execute(f"PRAGMA busy_timeout={busy_timeout_ms}")

    def _supported_schema_version(self) -> int:
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise QueueStoreError(
                f"资料数据库版本 {version} 高于当前支持版本 {SCHEMA_VERSION}，"
                "请更新 FoilPage 后再打开"
            )
        return version

    def _schema_is_current(self) -> bool:
        # One read snapshot prevents mixing schema observations across another
        # connection's migration. BEGIN (deferred) takes no SQLite writer lock.
        self._conn.execute("BEGIN")
        try:
            if self._supported_schema_version() != SCHEMA_VERSION:
                return False
            tables = {
                row["name"]: row["type"] for row in self._conn.execute(
                    "SELECT name,type FROM sqlite_master WHERE name IN ('jobs','manifests')"
                )
            }
            if tables != {"jobs": "table", "manifests": "table"}:
                return False
            for table, expected in _SCHEMA_COLUMNS.items():
                columns = {
                    row["name"]: row for row in self._conn.execute(f"PRAGMA table_xinfo({table})")
                }
                for name, definition in expected.items():
                    row = columns.get(name)
                    if row is None or row["hidden"] != 0 or (
                        row["type"].upper(), row["notnull"], row["dflt_value"], row["pk"]
                    ) != definition:
                        return False
                # The PK must remain a unique key on the expected single column.
                primary = [row for row in self._conn.execute(f"PRAGMA index_list({table})")
                           if row["origin"] == "pk"]
                primary_key = "id" if table == "jobs" else "job_id"
                if len(primary) != 1 or primary[0]["unique"] != 1 or primary[0]["partial"] != 0:
                    return False
                key_columns = [(row["name"], row["desc"], row["coll"], row["cid"] >= 0)
                               for row in self._conn.execute(
                                   'PRAGMA index_xinfo("' + primary[0]["name"].replace('"', '""') + '")'
                               ) if row["key"]]
                if key_columns != [(primary_key, 0, "BINARY", True)]:
                    return False
            foreign_keys = [
                (row["table"], row["from"], row["to"], row["on_update"], row["on_delete"], row["match"])
                for row in self._conn.execute("PRAGMA foreign_key_list(manifests)")
            ]
            if foreign_keys != [("jobs", "job_id", "id", "NO ACTION", "NO ACTION", "NONE")]:
                return False
            indexes = {row["name"]: row for row in self._conn.execute("PRAGMA index_list(jobs)")}
            expected_indexes = (
                ("idx_jobs_status_created", 0, [("status", 0, "BINARY", True), ("created_at", 0, "BINARY", True)]),
                ("idx_jobs_created_id", 0, [("created_at", 0, "BINARY", True), ("id", 0, "BINARY", True)]),
                ("idx_jobs_source_status", 0, [("source_path", 0, "BINARY", True), ("status", 0, "BINARY", True)]),
                ("idx_jobs_active_status", 1, [("status", 0, "BINARY", True), ("created_at", 0, "BINARY", True)]),
            )
            for index_name, expected_partial, expected_columns in expected_indexes:
                index = indexes.get(index_name)
                if (
                    index is None
                    or index["unique"] != 0
                    or index["partial"] != expected_partial
                    or index["origin"] != "c"
                ):
                    return False
                index_columns = [(row["name"], row["desc"], row["coll"], row["cid"] >= 0)
                                 for row in self._conn.execute(f"PRAGMA index_xinfo({index_name})")
                                 if row["key"]]
                if index_columns != expected_columns:
                    return False
            return True
        finally:
            self._conn.rollback()

    def _migrate(self) -> None:
        with self._lock, self._conn:
            # Desktop and worker can open the same old database together. Acquire
            # the write transaction before inspecting columns to make ALTER idempotent.
            self._conn.execute("BEGIN IMMEDIATE")
            self._supported_schema_version()
            columns = {
                row["name"] for row in self._conn.execute("PRAGMA table_info(jobs)")
            }
            for name, definition in _MIGRATION_COLUMNS.items():
                if name not in columns:
                    self._conn.execute(
                        f"ALTER TABLE jobs ADD COLUMN {name} {definition}"
                    )
            manifest_columns = {
                row["name"] for row in self._conn.execute("PRAGMA table_info(manifests)")
            }
            if "metadata_json" not in manifest_columns:
                self._conn.execute(
                    "ALTER TABLE manifests ADD COLUMN metadata_json TEXT NOT NULL DEFAULT '{}'"
                )
            self._conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    @contextmanager
    def _write_transaction(self) -> Iterator[None]:
        # A connection context starts its implicit transaction only on DML.
        # Acquire SQLite's writer before reading a status/lease/cancel flag so
        # independent desktop/worker connections cannot validate a stale row or
        # upgrade a stale WAL read snapshot. The existing busy_timeout applies
        # here; failures roll back the complete operation without replaying it.
        with self._lock:
            if self._conn.in_transaction:
                yield
                return
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                yield

    def enqueue(self, job: Job) -> None:
        with self._lock, self._conn:
            self._insert_queued(self._conn, job)

    def _source_in_use(self, source: str, *, exclude: str | None = None) -> bool:
        return self._conn.execute(
            """SELECT 1 FROM jobs WHERE source_path=? AND status IN ('queued','running','retryable')
               AND (? IS NULL OR id<>?) LIMIT 1""",
            (source, exclude, exclude),
        ).fetchone() is not None

    def enqueue_if_idle(self, job: Job) -> bool:
        """Check and reserve a source in one writer transaction across processes."""
        with self._write_transaction():
            if self._source_in_use(job["source_path"]):
                return False
            self._insert_queued(self._conn, job)
            return True

    @staticmethod
    def _insert_queued(connection: sqlite3.Connection, job: Job) -> None:
        """Insert into an existing transaction in the shared library database."""
        item = validate.coerce_job(job)
        validate.validate_job(item)
        if item["status"] != "queued":
            raise QueueStateError("enqueue 只接受 queued 作业")
        connection.execute(
                """
                INSERT INTO jobs
                  (id, source_path, output_dir, status, whisper_model, device,
                   language, content_mode, progress, source_title, result_category, error, raw_path, final_path,
                   created_at, updated_at, worker_id, claimed_at, heartbeat_at,
                   attempts, max_attempts, cancel_requested, body_enabled_override,
                   agent_level_override)
                VALUES (:id, :source_path, :output_dir, :status, :whisper_model,
                        :device, :language, :content_mode, :progress, :source_title, :result_category, :error, :raw_path,
                        :final_path, :created_at, :updated_at, :worker_id,
                        :claimed_at, :heartbeat_at, :attempts, :max_attempts,
                        :cancel_requested, :body_enabled_override, :agent_level_override)
                """,
                QueueStore._job_row(item),
        )

    def update_status(
        self,
        job_id: str,
        status: str,
        error: Optional[dict] = None,
        *,
        worker_id: Optional[str] = None,
        epoch: int | None = None,
    ) -> Job:
        if status not in validate._JOB_STATUSES:
            raise validate.ContractValidationError(f"Job.status 非法: {status!r}")
        with self._write_transaction():
            row = self._require_job_row(job_id)
            current = row["status"]
            if epoch is not None:
                expected_epoch = int(epoch)
                if (
                    current != "running"
                    or row["epoch"] != expected_epoch
                    or (worker_id is not None and row["worker_id"] != worker_id)
                ):
                    raise LeaseLostError(f"Worker 租约代次已失效: job_id={job_id}, epoch={expected_epoch}")
                if status not in _UPDATE_TRANSITIONS[current]:
                    raise QueueStateError(f"非法状态转换: {current} -> {status}")
                where = "WHERE id=:id AND status='running' AND epoch=:epoch"
                params = {
                    "id": job_id,
                    "status": status,
                    "error": _error_json(error),
                    "updated_at": _now(),
                    "epoch": expected_epoch,
                }
                if worker_id is not None:
                    where += " AND worker_id=:worker_id"
                    params["worker_id"] = worker_id
                cursor = self._conn.execute(
                    f"""
                    UPDATE jobs
                       SET status=:status, error=:error, updated_at=:updated_at,
                           worker_id=NULL, claimed_at=NULL, heartbeat_at=NULL,
                           cancel_requested=0
                     {where}
                    """,
                    params,
                )
                if cursor.rowcount == 0:
                    raise LeaseLostError(f"Worker 租约代次已失效: job_id={job_id}, epoch={expected_epoch}")
                return self._row_to_job(self._require_job_row(job_id))
            if status not in _UPDATE_TRANSITIONS[current]:
                raise QueueStateError(f"非法状态转换: {current} -> {status}")
            self._assert_owner(row, worker_id)
            self._conn.execute(
                """
                UPDATE jobs
                   SET status=:status, error=:error, updated_at=:updated_at,
                       worker_id=NULL, claimed_at=NULL, heartbeat_at=NULL,
                       cancel_requested=0
                 WHERE id=:id
                """,
                {
                    "id": job_id,
                    "status": status,
                    "error": _error_json(error),
                    "updated_at": _now(),
                },
            )
            return self._row_to_job(self._require_job_row(job_id))

    def save_manifest(
        self,
        manifest: Manifest,
        *,
        worker_id: Optional[str] = None,
        epoch: int | None = None,
    ) -> None:
        validate.validate_manifest(manifest)
        with self._write_transaction():
            row = self._require_job_row(manifest["job_id"])
            if epoch is not None:
                expected_epoch = int(epoch)
                if (
                    row["status"] != "running"
                    or row["epoch"] != expected_epoch
                    or (worker_id is not None and row["worker_id"] != worker_id)
                ):
                    raise LeaseLostError(
                        f"Worker 租约代次已失效: job_id={manifest['job_id']}, epoch={expected_epoch}"
                    )
            else:
                if row["status"] != "running":
                    raise QueueStateError(
                        f"manifest 只能完成 running 作业，当前为 {row['status']}"
                    )
                self._assert_owner(row, worker_id)
            if row["cancel_requested"]:
                raise CancellationRequestedError("作业已请求取消，拒绝保存 manifest")
            if not _source_paths_equivalent(manifest["source_path"], row["source_path"]):
                raise QueueStateError("Manifest.source_path 与 Job.source_path 不一致")
            completed_tags = row["tags"]
            if manifest.get("agent_status") == "done" and manifest.get("agent_tags"):
                completed_tags = json.dumps(validate.coerce_tags(manifest["agent_tags"]), ensure_ascii=False)
            manifest_to_save = manifest
            if "open_count" not in manifest:
                prev_row = self._conn.execute(
                    "SELECT metadata_json FROM manifests WHERE job_id=?", (manifest["job_id"],)
                ).fetchone()
                if prev_row is not None:
                    try:
                        prev_meta = json.loads(prev_row["metadata_json"] or "{}")
                    except (ValueError, TypeError):
                        prev_meta = {}
                    prev_count = prev_meta.get("open_count") if isinstance(prev_meta, dict) else None
                    if isinstance(prev_count, int) and not isinstance(prev_count, bool) and prev_count > 0:
                        manifest_to_save = {**manifest, "open_count": prev_count}
            self._conn.execute(
                """
                INSERT INTO manifests
                  (job_id, source_path, source_sha256, backend, model, language,
                   duration_sec, raw_path, final_path, content_mode,
                   prompt_version, created_at, metadata_json)
                VALUES (:job_id, :source_path, :source_sha256, :backend, :model,
                        :language, :duration_sec, :raw_path, :final_path,
                        :content_mode, :prompt_version, :created_at, :metadata_json)
                ON CONFLICT(job_id) DO UPDATE SET
                    source_path=excluded.source_path,
                    source_sha256=excluded.source_sha256,
                    backend=excluded.backend,
                    model=excluded.model,
                    language=excluded.language,
                    duration_sec=excluded.duration_sec,
                    raw_path=excluded.raw_path,
                    final_path=excluded.final_path,
                    content_mode=excluded.content_mode,
                    prompt_version=excluded.prompt_version,
                    created_at=excluded.created_at,
                    metadata_json=excluded.metadata_json
                """,
                self._manifest_row(manifest_to_save),
            )
            update_params = {
                "job_id": manifest["job_id"],
                "raw_path": manifest["raw_path"],
                "final_path": manifest["final_path"],
                "content_mode": manifest["content_mode"],
                "updated_at": _now(),
                "tags": completed_tags,
            }
            where_clause = "WHERE id=:job_id AND status='running'"
            if epoch is not None:
                where_clause += " AND epoch=:epoch"
                update_params["epoch"] = int(epoch)
                if worker_id is not None:
                    where_clause += " AND worker_id=:worker_id"
                    update_params["worker_id"] = worker_id
            cursor = self._conn.execute(
                f"""
                UPDATE jobs
                   SET status='done', progress=1.0, raw_path=:raw_path, final_path=:final_path,
                       content_mode=:content_mode, error=NULL, updated_at=:updated_at, worker_id=NULL,
                       claimed_at=NULL, heartbeat_at=NULL, cancel_requested=0, tags=:tags
                 {where_clause}
                """,
                update_params,
            )
            if cursor.rowcount != 1:
                if epoch is not None:
                    raise LeaseLostError(
                        f"Worker 租约代次已失效: job_id={manifest['job_id']}, epoch={int(epoch)}"
                    )
                raise QueueStateError("完成作业失败：running 行未更新")
            self._write_stage_metadata(manifest["job_id"], manifest)

    def replace_manifest(self, manifest: Manifest, *, postprocess_prefix: str = "") -> None:
        """Publish a result, merging postprocessing fields under the same SQLite lock."""
        validate.validate_manifest(manifest)
        with self._write_transaction():
            # Serialize the cleared-marker check with writers on other connections.
            row = self._require_job_row(manifest["job_id"])
            if row["status"] != "done":
                raise QueueStateError("只有已完成任务可重转译")
            if not _source_paths_equivalent(manifest["source_path"], row["source_path"]):
                raise QueueStateError("Manifest.source_path 与 Job.source_path 不一致")
            current = self._conn.execute(
                "SELECT * FROM manifests WHERE job_id=?", (manifest["job_id"],)
            ).fetchone()
            live = self._row_to_manifest(current) if current else None
            if live and live.get("text_outputs_cleared"):
                raise QueueStateError("文本已删除，请重新转写后再生成产物")
            if postprocess_prefix:
                if not live or any(live.get(key) != manifest.get(key)
                                   for key in ("raw_path", "final_path", "segments_path")):
                    raise QueueStateError("文稿来源已变更，请重新执行")
                live.update((key, value) for key, value in manifest.items() if key.startswith(postprocess_prefix))
                manifest = live
            self._conn.execute(
                """
                UPDATE manifests SET source_sha256=:source_sha256, backend=:backend,
                   model=:model, language=:language, duration_sec=:duration_sec,
                   raw_path=:raw_path, final_path=:final_path, content_mode=:content_mode,
                   prompt_version=:prompt_version, created_at=:created_at,
                   metadata_json=:metadata_json
                 WHERE job_id=:job_id
                """, self._manifest_row(manifest)
            )
            self._conn.execute(
                """UPDATE jobs SET raw_path=?, final_path=?, content_mode=?,
                   updated_at=? WHERE id=? AND status='done'""",
                (manifest["raw_path"], manifest["final_path"], manifest["content_mode"],
                 _now(), manifest["job_id"]),
            )
            self._write_stage_metadata(manifest["job_id"], manifest)

    def merge_settlement(self, published: Manifest, metadata: dict, *, epoch: int | None = None) -> bool:
        """Merge billing counters into the live result after the remote call has finished."""
        charges = {key: value for key, value in _stage_metadata(metadata, strict=True).items()
                   if key.endswith(("_billing_mode", "_usage_units", "_request_count"))}
        if not charges:
            return False
        job_id = published["job_id"]
        with self._write_transaction():
            job = self._require_job_row(job_id)
            if job["status"] != "done" or (epoch is not None and job["epoch"] != epoch):
                return False
            row = self._conn.execute(
                "SELECT final_path, metadata_json FROM manifests WHERE job_id=?", (job_id,)
            ).fetchone()
            if not row or row["final_path"] != published["final_path"]:
                return False
            current = _safe_json_dict(row["metadata_json"])
            if current is None or current.get("text_outputs_cleared"):
                return False
            current.update(charges)
            self._conn.execute(
                "UPDATE manifests SET metadata_json=? WHERE job_id=?",
                (json.dumps(current, ensure_ascii=False), job_id),
            )
            self._write_stage_metadata(job_id, charges)
            return True

    def record_document_open(self, job_id: str) -> int:
        """Atomically increment the open count in manifest metadata without altering jobs.updated_at."""
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute(
                "SELECT metadata_json FROM manifests WHERE job_id=?", (job_id,)
            ).fetchone()
            if row is None:
                return 0
            try:
                meta = json.loads(row["metadata_json"] or "{}")
            except (ValueError, TypeError):
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            raw_count = meta.get("open_count")
            current = (
                raw_count
                if isinstance(raw_count, int) and not isinstance(raw_count, bool) and raw_count >= 0
                else 0
            )
            next_count = current + 1
            meta["open_count"] = next_count
            self._conn.execute(
                "UPDATE manifests SET metadata_json=? WHERE job_id=?",
                (json.dumps(meta, ensure_ascii=False), job_id),
            )
            return next_count

    def _write_stage_metadata(
        self,
        job_id: str,
        changes: dict,
        *,
        worker_id: Optional[str] = None,
        epoch: int | None = None,
    ) -> None:
        row = self._require_job_row(job_id)
        try:
            current = json.loads(row["stage_metadata_json"])
        except (ValueError, TypeError):
            current = {}
        current = _stage_metadata(current if isinstance(current, dict) else {})
        current.update(_stage_metadata(changes, strict=True))
        where = "WHERE id=?"
        params: list[object] = [json.dumps(current, ensure_ascii=False), _now(), job_id]
        if epoch is not None:
            where += " AND status='running' AND epoch=?"
            params.append(int(epoch))
            if worker_id is not None:
                where += " AND worker_id=?"
                params.append(worker_id)
        cursor = self._conn.execute(
            f"UPDATE jobs SET stage_metadata_json=?, updated_at=? {where}",
            params,
        )
        if epoch is not None and cursor.rowcount == 0:
            raise LeaseLostError(
                f"Worker 租约代次已失效: job_id={job_id}, epoch={int(epoch)}"
            )

    def set_stage_metadata(
        self,
        job_id: str,
        changes: dict,
        *,
        worker_id: Optional[str] = None,
        epoch: int | None = None,
    ) -> None:
        """Persist execution snapshots even when ASR/AI is cancelled before a manifest exists."""
        with self._write_transaction():
            row = self._require_job_row(job_id)
            self._assert_owner(row, worker_id, epoch=epoch)
            self._write_stage_metadata(job_id, changes, worker_id=worker_id, epoch=epoch)

    def get_job(self, job_id: str) -> Optional[Job]:
        with self._lock:
            row = self._conn.execute(
                _JOB_SELECT + " WHERE j.id=?", (job_id,)
            ).fetchone()
            return self._row_to_job(row) if row else None

    def get_jobs_by_ids(self, job_ids: Iterable[str]) -> dict[str, dict]:
        """Batch fetch jobs by ID, chunked at <=500 parameters per SQLite query."""
        unique = list(dict.fromkeys(jid for jid in job_ids if isinstance(jid, str) and jid))
        if not unique:
            return {}
        found: dict[str, dict] = {}
        with self._lock:
            for start in range(0, len(unique), 500):
                batch = unique[start:start + 500]
                marks = ",".join("?" for _ in batch)
                rows = self._conn.execute(
                    _JOB_SELECT + f" WHERE j.id IN ({marks})",
                    batch,
                ).fetchall()
                for row in rows:
                    found[row["id"]] = self._row_to_job(row)
        return found

    def archive_completed_jobs(self, job_ids: Iterable[str] | None = None) -> int:
        """Archive unarchived done jobs in a single write transaction."""
        now = _now()
        if job_ids is None:
            with self._write_transaction():
                cursor = self._conn.execute(
                    "UPDATE jobs SET archived=1, updated_at=? WHERE status='done' AND archived=0",
                    (now,),
                )
                return cursor.rowcount
        unique = list(dict.fromkeys(jid for jid in job_ids if isinstance(jid, str) and jid))
        if not unique:
            return 0
        total = 0
        with self._write_transaction():
            for start in range(0, len(unique), 500):
                batch = unique[start:start + 500]
                marks = ",".join("?" for _ in batch)
                cursor = self._conn.execute(
                    f"UPDATE jobs SET archived=1, updated_at=? WHERE status='done' AND archived=0 AND id IN ({marks})",
                    (now, *batch),
                )
                total += cursor.rowcount
        return total

    def _set_result_categories_returning(self, job_ids: Iterable[str], category: str) -> list[str]:
        clean = " ".join(str(category or "").replace("\x00", "").split()).strip()[:40]
        if not clean:
            raise ValueError("文本分类不能为空")
        unique = list(dict.fromkeys(jid for jid in job_ids if isinstance(jid, str) and jid))
        if not unique:
            return []
        now = _now()
        updated_set: set[str] = set()
        with self._write_transaction():
            for start in range(0, len(unique), 500):
                batch = unique[start:start + 500]
                marks = ",".join("?" for _ in batch)
                rows = self._conn.execute(
                    f"UPDATE jobs SET result_category=?, updated_at=? WHERE status='done' AND id IN ({marks}) RETURNING id",
                    (clean, now, *batch),
                ).fetchall()
                updated_set.update(row[0] for row in rows)
        return [jid for jid in unique if jid in updated_set]

    def set_result_categories_batch(self, job_ids: Iterable[str], category: str) -> int:
        """Batch update result_category for done jobs in a single write transaction."""
        return len(self._set_result_categories_returning(job_ids, category))

    def set_source_title(
        self,
        job_id: str,
        title: str,
        *,
        worker_id: Optional[str] = None,
        epoch: int | None = None,
    ) -> None:
        """Persist a human title without changing the media file path."""
        clean = " ".join(str(title or "").replace("\x00", "").split()).strip()[:240]
        if not clean:
            return
        with self._write_transaction():
            row = self._require_job_row(job_id)
            if epoch is not None:
                self._assert_owner(row, worker_id, epoch=epoch, allow_completed_epoch=True)
                expected_epoch = int(epoch)
                where = "WHERE id=? AND epoch=?"
                params: list[object] = [clean, _now(), job_id, expected_epoch]
                if row["status"] == "running":
                    where += " AND status='running'"
                    if worker_id is not None:
                        where += " AND worker_id=?"
                        params.append(worker_id)
                else:
                    where += " AND status='done'"
                cursor = self._conn.execute(
                    f"UPDATE jobs SET source_title=?, updated_at=? {where}",
                    params,
                )
                if cursor.rowcount == 0:
                    raise LeaseLostError(
                        f"Worker 租约代次已失效: job_id={job_id}, epoch={expected_epoch}"
                    )
                return
            if worker_id is not None:
                self._assert_owner(row, worker_id)
            self._conn.execute(
                "UPDATE jobs SET source_title=?, updated_at=? WHERE id=?",
                (clean, _now(), job_id),
            )

    def set_result_category(self, job_id: str, category: str) -> Job:
        clean = " ".join(str(category or "").replace("\x00", "").split()).strip()[:40]
        if not clean:
            raise ValueError("文本分类不能为空")
        with self._write_transaction():
            row = self._require_job_row(job_id)
            if row["status"] != "done":
                raise QueueStateError("仅已完成任务可以设置文本分类")
            self._conn.execute(
                "UPDATE jobs SET result_category=?, updated_at=? WHERE id=?",
                (clean, _now(), job_id),
            )
            return self._row_to_job(self._require_job_row(job_id))

    def set_tags(self, job_id: str, tags: list[str]) -> list[str]:
        """Persist the tag list for a completed text asset (deduped, validated)."""
        cleaned = validate.coerce_tags(tags)
        with self._write_transaction():
            row = self._require_job_row(job_id)
            if row["status"] != "done":
                raise QueueStateError("仅已完成任务可以设置标签")
            self._conn.execute(
                "UPDATE jobs SET tags=?, updated_at=? WHERE id=?",
                (json.dumps(cleaned, ensure_ascii=False), _now(), job_id),
            )
            return cleaned

    def batch_update_tags(
        self,
        job_ids: list[str],
        *,
        add_tags: list[str] | None = None,
        remove_tags: list[str] | None = None,
        replace_tags: list[str] | None = None,
    ) -> tuple[dict[str, list[str]], list[str]]:
        """Atomically add/remove/replace tags across completed jobs without bumping updated_at.

        Returns ``(tags_by_job_id, skipped_job_ids)``.
        """
        unique_ids = list(dict.fromkeys(jid for jid in job_ids if isinstance(jid, str) and jid))
        if not unique_ids:
            return {}, []
        replace_list = validate.coerce_tags(replace_tags) if replace_tags is not None else None
        add_list = validate.coerce_tags(add_tags or []) if replace_list is None else []
        remove_set = set(validate.coerce_tags(remove_tags or [])) if replace_list is None else set()
        updated: dict[str, list[str]] = {}
        skipped: list[str] = []
        with self._write_transaction():
            for job_id in unique_ids:
                row = self._conn.execute(
                    "SELECT id, status, tags FROM jobs WHERE id=?", (job_id,)
                ).fetchone()
                if row is None or row["status"] != "done":
                    skipped.append(job_id)
                    continue
                if replace_list is not None:
                    next_tags = list(replace_list)
                else:
                    try:
                        current = json.loads(row["tags"]) if row["tags"] else []
                    except (ValueError, TypeError):
                        current = []
                    if not isinstance(current, list):
                        current = []
                    merged = [t for t in current if isinstance(t, str) and t not in remove_set]
                    seen = set(merged)
                    for tag in add_list:
                        if tag not in seen:
                            seen.add(tag)
                            merged.append(tag)
                    try:
                        next_tags = validate.coerce_tags(merged)
                    except validate.ContractValidationError:
                        skipped.append(job_id)
                        continue
                self._conn.execute(
                    "UPDATE jobs SET tags=? WHERE id=?",
                    (json.dumps(next_tags, ensure_ascii=False), job_id),
                )
                updated[job_id] = next_tags
        return updated, skipped

    def update_document_metadata(
        self, job_id: str, *, expected_revision: str,
        title: str | None = None, tags: list[str] | None = None,
        category: str | None = None,
    ) -> dict:
        """Compare and update completed-document metadata in one DB transaction.

        The writer is acquired before reading, so a desktop or a finishing
        Worker on another connection cannot change the fields between the
        revision check and this update.
        """
        from engine.agent_protocol import DocumentRevisionConflict, document_metadata
        if not isinstance(expected_revision, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_revision):
            raise ValueError("文稿版本无效")
        if title is tags is category is None:
            raise ValueError("至少提供一个文稿字段")
        clean_title = None
        clean_category = None
        clean_tags = None
        if title is not None:
            if not isinstance(title, str):
                raise ValueError("标题格式无效")
            clean_title = " ".join(title.replace("\x00", "").split()).strip()
            if not clean_title or len(clean_title) > 240:
                raise ValueError("标题应为 1 到 240 字")
        if category is not None:
            if not isinstance(category, str):
                raise ValueError("分类格式无效")
            clean_category = " ".join(category.replace("\x00", "").split()).strip()
            if not clean_category or len(clean_category) > 40:
                raise ValueError("分类应为 1 到 40 字")
        if tags is not None:
            clean_tags = validate.coerce_tags(tags)
        with self._write_transaction():
            row = self._require_job_row(job_id)
            if row["status"] != "done":
                raise QueueStateError("仅已完成任务可以编辑文稿")
            before = self._row_to_job(row)
            current = document_metadata(before)
            if current["revision"] != expected_revision:
                raise DocumentRevisionConflict(current["revision"])
            self._conn.execute(
                "UPDATE jobs SET source_title=?, tags=?, result_category=?, updated_at=? WHERE id=?",
                (
                    before.get("source_title", "") if clean_title is None else clean_title,
                    json.dumps(before.get("tags") or [], ensure_ascii=False) if clean_tags is None
                    else json.dumps(clean_tags, ensure_ascii=False),
                    (before.get("result_category") or "未分类") if clean_category is None else clean_category,
                    _now(), job_id,
                ),
            )
            return document_metadata(self._row_to_job(self._require_job_row(job_id)))

    def set_archived(self, job_id: str, archived: bool) -> Job:
        """Mark a job as archived (hidden from workbench, kept in library)."""
        with self._write_transaction():
            row = self._require_job_row(job_id)
            if row["status"] != "done":
                raise QueueStateError("仅已完成任务可以归档")
            self._conn.execute(
                "UPDATE jobs SET archived=?, updated_at=? WHERE id=?",
                (1 if archived else 0, _now(), job_id),
            )
            return self._row_to_job(self._require_job_row(job_id))

    def clear_text_outputs(
        self, job_id: str, *,
        remove_files: Optional[Callable[[Job, Optional[Manifest]], Optional[ContextManager]]] = None,
    ) -> bool:
        """Clear text references while retaining the job, manifest and media links.

        The optional, scoped filesystem cleanup runs under the same SQLite
        writer transaction as the terminal-state check. Active workers cannot
        claim/requeue this job between validation and clearing its artifacts.
        A filesystem context can stage/restore its files on preparation or SQL
        failure. Commit happens before that context finalizes physical removal.
        """
        return self._remove_library_outputs(
            job_id, mode="text", stage=(lambda _db, job, manifest: remove_files(job, manifest)) if remove_files else None,
        )

    def remove_library_outputs(
        self, job_id: str, *, remove_record: bool,
        stage: Callable[[sqlite3.Connection, Job, Optional[Manifest]], ContextManager],
    ) -> bool:
        """Remove library outputs and update their related registrations in one write."""
        return self._remove_library_outputs(job_id, mode="record" if remove_record else "files", stage=stage)

    def _remove_library_outputs(self, job_id: str, *, mode: str, stage) -> bool:
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                row = self._require_job_row(job_id)
                if row["status"] in ("queued", "running", "retryable"):
                    raise QueueStateError("运行中的任务请先取消后再删除")
                manifest_row = self._conn.execute(
                    "SELECT * FROM manifests WHERE job_id=?", (job_id,)
                ).fetchone()
                manifest = self._row_to_manifest(manifest_row) if manifest_row else None
                has_text = row["raw_path"] or row["final_path"] or manifest and any(
                    manifest.get(key) for key in ("raw_path", "final_path", "segments_path", "translation_path",
                                                  "translation_segments_path", "distill_path"))
                if mode == "text" and not has_text:
                    self._conn.commit()
                    return False
                cleanup = stage(self._conn, self._row_to_job(row), manifest) if stage else None
                with cleanup if cleanup is not None else nullcontext():
                    # Commit inside the filesystem context: a failed COMMIT also
                    # restores staged text/sidecars before the outer rollback.
                    with self._conn:
                        if mode == "record":
                            self._conn.execute("DELETE FROM manifests WHERE job_id=?", (job_id,))
                            self._conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))
                        else:
                            self._conn.execute(
                                "UPDATE jobs SET raw_path=NULL, final_path=NULL, updated_at=? WHERE id=?",
                                (_now(), job_id),
                            )
                            if manifest is not None:
                                metadata = {
                                    key: value for key, value in _manifest_metadata(manifest).items()
                                    if not key.startswith(("translation_", "distill_", "verify_"))
                                }
                                metadata.update(segments_path="", text_outputs_cleared=True)
                                self._conn.execute(
                                    """UPDATE manifests SET raw_path='', final_path='', metadata_json=?
                                       WHERE job_id=?""",
                                    (json.dumps(metadata, ensure_ascii=False), job_id),
                                )
                return True
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.rollback()
                raise

    def delete_job(self, job_id: str, *, force: bool = False) -> bool:
        """Delete a job record; source and result files remain intact.

        Without ``force`` only terminal rows can be deleted. With ``force`` any
        row is removed immediately — the running worker/download coordinator
        observes the missing row as a cancellation and stops at its next check.
        """
        with self._write_transaction():
            row = self._require_job_row(job_id)
            if not force and row["status"] in ("queued", "running", "retryable"):
                raise QueueStateError("运行中的任务请先取消后再删除")
            self._conn.execute("DELETE FROM manifests WHERE job_id=?", (job_id,))
            return self._conn.execute("DELETE FROM jobs WHERE id=?", (job_id,)).rowcount == 1

    def get_manifest(self, job_id: str) -> Optional[Manifest]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM manifests WHERE job_id=?", (job_id,)
            ).fetchone()
            return self._row_to_manifest(row) if row else None

    def list_manifests(self) -> dict[str, Manifest]:
        """Load all manifests in one query to avoid N+1 reads on library listing."""
        with self._lock:
            rows = self._conn.execute("SELECT * FROM manifests").fetchall()
            return {row["job_id"]: self._row_to_manifest(row) for row in rows}

    def manifest_file_paths(self) -> list[tuple[str, str]]:
        """Get files referenced by live document, subtitle and translation metadata."""
        with self._lock:
            rows = self._conn.execute("SELECT * FROM manifests").fetchall()
        paths = []
        for row in rows:
            manifest = self._row_to_manifest(row)
            if not manifest.get("text_outputs_cleared"):
                paths.extend(
                    (manifest["job_id"], manifest[key])
                    for key in ("raw_path", "final_path", "segments_path", "translation_path", "translation_segments_path", "distill_path")
                    if manifest.get(key)
                )
                for entry in manifest.get("distill_versions") or ():
                    if isinstance(entry, dict) and entry.get("path"):
                        paths.append((manifest["job_id"], str(entry["path"])))
        return paths

    def list_jobs(self, status: Optional[str] = None) -> list[Job]:
        if status is not None and status not in validate._JOB_STATUSES:
            raise validate.ContractValidationError(f"Job.status 非法: {status!r}")
        with self._lock:
            if status is None:
                rows = self._conn.execute(
                    _JOB_SELECT + " ORDER BY j.created_at, j.id"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    _JOB_SELECT + " WHERE j.status=? ORDER BY j.created_at, j.id",
                    (status,),
                ).fetchall()
            return [self._row_to_job(row) for row in rows]

    def waiting_models(self) -> list[tuple[str, str]]:
        """Group waiting rows by requested model and user selection at deferral."""
        with self._lock:
            return [(row[0], row[1]) for row in self._conn.execute(
                f"""SELECT DISTINCT whisper_model, COALESCE(json_extract(error, '$.selected_model'), whisper_model)
                    FROM jobs WHERE status='queued' AND {_WAITING_MODEL}"""
            )]

    def resume_waiting_model(self, requested: str, selected_at_wait: str, ready: str) -> int:
        """Only wake jobs still waiting for this model. A cancel or a newer claim wins."""
        with self._write_transaction():
            return self._conn.execute(
                f"""UPDATE jobs SET whisper_model=?, error=NULL, updated_at=?
                    WHERE whisper_model=? AND status='queued' AND cancel_requested=0 AND {_WAITING_MODEL}
                      AND COALESCE(json_extract(error, '$.selected_model'), whisper_model)=?""",
                (ready, _now(), requested, selected_at_wait),
            ).rowcount

    def claim_next(self, worker_id: str = "worker-0") -> Optional[Job]:
        if not worker_id.strip():
            raise ValueError("worker_id 不得为空")
        with self._lock:
            # Read-only fast-check avoids taking an idle BEGIN IMMEDIATE write lock.
            if self._conn.execute(
                f"SELECT 1 FROM jobs WHERE status='queued' AND cancel_requested=0 AND NOT ({_WAITING_MODEL}) LIMIT 1"
            ).fetchone() is None:
                return None
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                row = self._conn.execute(
                    f"""
                    WITH queued AS (
                        SELECT id, attempts, max_attempts, created_at,
                               CASE WHEN json_valid(error) THEN COALESCE(
                                   json_extract(error, '$.code')='worker_shutdown_requeued'
                                   AND COALESCE(json_extract(error, '$.attempt_refunded'), 0)=0,
                                   0
                               ) ELSE 0 END AS refund_shutdown
                          FROM jobs AS pending
                          WHERE status='queued' AND cancel_requested=0
                            AND NOT ({_WAITING_MODEL})
                            AND NOT EXISTS (
                                SELECT 1 FROM jobs AS active
                                 WHERE active.source_path=pending.source_path AND active.status='running'
                            )
                    )
                    SELECT id, attempts, refund_shutdown FROM queued
                     WHERE attempts - refund_shutdown < max_attempts
                     ORDER BY created_at, id
                     LIMIT 1
                    """
                ).fetchone()
                if row is None:
                    self._conn.execute("COMMIT")
                    return None
                now = _now()
                cursor = self._conn.execute(
                    """
                    UPDATE jobs
                       SET status='running', worker_id=:worker_id,
                           claimed_at=:now, heartbeat_at=:now,
                           attempts=:attempts, updated_at=:now, error=NULL,
                           progress=0, epoch=epoch+1
                     WHERE id=:id AND status='queued'
                    """,
                    {"worker_id": worker_id, "now": now, "id": row["id"],
                     # Older shutdown rows still include the interrupted claim.
                     "attempts": max(0, row["attempts"] - row["refund_shutdown"]) + 1},
                )
                if cursor.rowcount != 1:
                    raise QueueStateError("原子领取失败")
                claimed = self._require_job_row(row["id"])
                self._conn.execute("COMMIT")
                return self._row_to_job(claimed)
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    def heartbeat(self, job_id: str, worker_id: str, *, epoch: int | None = None) -> bool:
        with self._lock, self._conn:
            if epoch is not None:
                expected_epoch = int(epoch)
                cursor = self._conn.execute(
                    """
                    UPDATE jobs SET heartbeat_at=:now, updated_at=:now
                     WHERE id=:id AND status='running' AND worker_id=:worker_id AND epoch=:epoch
                    """,
                    {"now": _now(), "id": job_id, "worker_id": worker_id, "epoch": expected_epoch},
                )
                if cursor.rowcount == 0:
                    raise LeaseLostError(f"Worker 租约代次已失效: job_id={job_id}, epoch={expected_epoch}")
                return True
            cursor = self._conn.execute(
                """
                UPDATE jobs SET heartbeat_at=:now, updated_at=:now
                 WHERE id=:id AND status='running' AND worker_id=:worker_id
                """,
                {"now": _now(), "id": job_id, "worker_id": worker_id},
            )
            return cursor.rowcount == 1

    def update_progress(
        self,
        job_id: str,
        progress: float,
        worker_id: str,
        *,
        epoch: int | None = None,
    ) -> Job:
        """Persist determinate progress for the worker that owns a running job."""
        value = float(progress)
        if not 0.0 <= value <= 1.0:
            raise validate.ContractValidationError("Job.progress 必须在 [0,1]")
        with self._write_transaction():
            row = self._require_job_row(job_id)
            if epoch is not None:
                expected_epoch = int(epoch)
                if row["status"] != "running" or row["worker_id"] != worker_id or row["epoch"] != expected_epoch:
                    raise LeaseLostError(f"Worker 租约代次已失效: job_id={job_id}, epoch={expected_epoch}")
                cursor = self._conn.execute(
                    "UPDATE jobs SET progress=?, updated_at=? WHERE id=? AND status='running' AND worker_id=? AND epoch=?",
                    (value, _now(), job_id, worker_id, expected_epoch),
                )
                if cursor.rowcount == 0:
                    raise LeaseLostError(f"Worker 租约代次已失效: job_id={job_id}, epoch={expected_epoch}")
                return self._row_to_job(self._require_job_row(job_id))
            if row["status"] != "running":
                raise QueueStateError("只能更新 running 作业的进度")
            self._assert_owner(row, worker_id)
            self._conn.execute(
                "UPDATE jobs SET progress=?, updated_at=? WHERE id=?",
                (value, _now(), job_id),
            )
            return self._row_to_job(self._require_job_row(job_id))

    def is_cancel_requested(self, job_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT cancel_requested FROM jobs WHERE id=?", (job_id,)
            ).fetchone()
            if row is None:
                # 行已被强制删除：视为已取消，让 worker/下载协调器尽快停止。
                return True
            return bool(row["cancel_requested"])

    def request_cancel(self, job_id: str) -> Job:
        with self._write_transaction():
            row = self._require_job_row(job_id)
            now = _now()
            if row["status"] in ("queued", "retryable"):
                self._conn.execute(
                    """
                    UPDATE jobs
                       SET status='cancelled', cancel_requested=0,
                           updated_at=?, error=NULL
                     WHERE id=?
                    """,
                    (now, job_id),
                )
            elif row["status"] == "running":
                self._conn.execute(
                    "UPDATE jobs SET cancel_requested=1, updated_at=? WHERE id=?",
                    (now, job_id),
                )
            return self._row_to_job(self._require_job_row(job_id))

    def requeue(self, job_id: str) -> Job:
        with self._write_transaction():
            row = self._require_job_row(job_id)
            if row["status"] not in ("retryable", "failed", "cancelled"):
                raise QueueStateError(
                    f"只有 retryable/failed/cancelled 可重排队，当前为 {row['status']}"
                )
            if row["attempts"] >= row["max_attempts"]:
                raise QueueStateError("已达到最大尝试次数，不能重排队")
            if self._source_in_use(row["source_path"], exclude=job_id):
                raise QueueStateError("同一媒体已有活跃转写任务")
            self._conn.execute(
                """
                UPDATE jobs
                   SET status='queued', progress=0, error=NULL, updated_at=?, worker_id=NULL,
                       claimed_at=NULL, heartbeat_at=NULL, cancel_requested=0
                 WHERE id=?
                """,
                (_now(), job_id),
            )
            return self._row_to_job(self._require_job_row(job_id))

    def recover_stale_jobs(self, lease_timeout_sec: float = 300.0) -> list[str]:
        if lease_timeout_sec < 0:
            raise ValueError("lease_timeout_sec 必须 >= 0")
        # Cheap read-only existence check avoids acquiring BEGIN IMMEDIATE when
        # no running job exists. Whenever any running row exists, lease expiry
        # validation still happens strictly inside BEGIN IMMEDIATE below.
        with self._lock:
            has_running = self._conn.execute(
                "WITH _running_probe AS (SELECT 1 FROM jobs WHERE status='running' LIMIT 1) "
                "SELECT 1 FROM _running_probe"
            ).fetchone()
        if has_running is None:
            return []
        cutoff = (datetime.now() - timedelta(seconds=lease_timeout_sec)).isoformat(
            timespec="seconds"
        )
        recovered: list[str] = []
        with self._write_transaction():
            rows = self._conn.execute(
                """
                SELECT * FROM jobs
                 WHERE status='running'
                   AND COALESCE(heartbeat_at, claimed_at, updated_at) <= ?
                 ORDER BY created_at, id
                """,
                (cutoff,),
            ).fetchall()
            for row in rows:
                if row["cancel_requested"]:
                    status = "cancelled"
                    error = None
                elif row["attempts"] < row["max_attempts"]:
                    status = "queued"
                    error = {
                        "code": "worker_lease_expired",
                        "message": "Worker 心跳超时，作业已自动重新排队",
                    }
                else:
                    status = "failed"
                    error = {
                        "code": "worker_lease_expired",
                        "message": "Worker 心跳超时且已达到最大尝试次数",
                    }
                self._conn.execute(
                    """
                    UPDATE jobs
                       SET status=:status,
                           progress=CASE WHEN :status='queued' THEN 0 ELSE progress END,
                           error=:error, updated_at=:now,
                           worker_id=NULL, claimed_at=NULL, heartbeat_at=NULL,
                           cancel_requested=0
                     WHERE id=:id AND status='running'
                    """,
                    {
                        "status": status,
                        "error": _error_json(error),
                        "now": _now(),
                        "id": row["id"],
                    },
                )
                recovered.append(row["id"])
        return recovered

    def requeue_interrupted(
        self,
        job_id: str,
        *,
        worker_id: str | None = None,
        epoch: int | None = None,
        deferred: dict | None = None,
    ) -> bool:
        """Return an interrupted claim and restore its retry allowance.

        Pending cancellation wins when an unavailable prerequisite defers work.
        Shutdown callers still own the transition to cancelled on a false return.
        The refund marker also distinguishes these rows from older shutdowns.
        """
        with self._write_transaction():
            cursor = self._conn.execute(
                """
                UPDATE jobs
                   SET status=CASE WHEN cancel_requested THEN 'cancelled' ELSE 'queued' END,
                       progress=0, attempts=MAX(0, attempts - 1),
                       error=CASE WHEN cancel_requested THEN NULL ELSE :error END,
                       cancel_requested=0, updated_at=:now,
                       worker_id=NULL, claimed_at=NULL, heartbeat_at=NULL
                 WHERE id=:id AND status='running' AND (cancel_requested=0 OR :deferred)
                   AND (:worker_id IS NULL OR worker_id=:worker_id)
                   AND (:epoch IS NULL OR epoch=:epoch)
                """,
                {
                    "error": _error_json({**(deferred or {
                        "code": "worker_shutdown_requeued", "message": "应用退出中断，任务已重新排队",
                    }), "attempt_refunded": True}),
                    "deferred": deferred is not None,
                    "now": _now(),
                    "id": job_id,
                    "worker_id": worker_id,
                    "epoch": None if epoch is None else int(epoch),
                },
            )
            if cursor.rowcount and deferred and deferred["code"] == "model_missing":
                # Newly queued siblings need not demux large videos to discover
                # the same missing cache. Preserve retries and shutdown markers.
                self._conn.execute(
                    """UPDATE jobs SET error=?, updated_at=?
                       WHERE status='queued' AND whisper_model=? AND attempts=0
                         AND error IS NULL AND cancel_requested=0""",
                    (_error_json(deferred), _now(), deferred["model"]),
                )
            return cursor.rowcount > 0

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    def _require_job_row(self, job_id: str) -> sqlite3.Row:
        row = self._conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise JobNotFoundError(f"作业不存在: {job_id}")
        return row

    @staticmethod
    def _assert_owner(
        row: sqlite3.Row,
        worker_id: Optional[str],
        *,
        epoch: int | None = None,
        allow_completed_epoch: bool = False,
    ) -> None:
        if epoch is not None:
            expected_epoch = int(epoch)
            if allow_completed_epoch and row["status"] == "done":
                if row["epoch"] != expected_epoch:
                    raise LeaseLostError(
                        f"Worker 租约代次已失效: job_id={row['id']}, epoch={expected_epoch}"
                    )
                return
            if (
                row["status"] != "running"
                or row["epoch"] != expected_epoch
                or (worker_id is not None and row["worker_id"] != worker_id)
            ):
                raise LeaseLostError(
                    f"Worker 租约代次已失效: job_id={row['id']}, epoch={expected_epoch}"
                )
            return
        if worker_id is not None and row["worker_id"] != worker_id:
            raise QueueStateError(
                f"Worker 租约不匹配: expected={row['worker_id']!r}, got={worker_id!r}"
            )

    @staticmethod
    def _job_row(job: Job) -> dict:
        return {
            "id": job["id"],
            "source_path": job["source_path"],
            "output_dir": job["output_dir"],
            "status": job["status"],
            "whisper_model": job["whisper_model"],
            "device": job["device"],
            "language": job["language"],
            "content_mode": job["content_mode"],
            "progress": float(job.get("progress", 0.0)),
            "source_title": job.get("source_title", "") or None,
            "result_category": job.get("result_category", "未分类") or "未分类",
            "error": _error_json(job.get("error")),
            "raw_path": job.get("raw_path"),
            "final_path": job.get("final_path"),
            "created_at": job["created_at"],
            "updated_at": job["updated_at"],
            "worker_id": job.get("worker_id"),
            "claimed_at": job.get("claimed_at"),
            "heartbeat_at": job.get("heartbeat_at"),
            "attempts": job.get("attempts", 0),
            "max_attempts": job.get("max_attempts", 3),
            "cancel_requested": int(job.get("cancel_requested", False)),
            "body_enabled_override": (
                None if job.get("body_enabled_override") is None
                else int(bool(job.get("body_enabled_override")))
            ),
            "agent_level_override": str(job.get("agent_level_override") or "") or None,
            "archived": int(job.get("archived", False)),
            "tags": json.dumps(job.get("tags") or [], ensure_ascii=False),
        }

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> Job:
        job = {
            "id": row["id"],
            "source_path": row["source_path"],
            "output_dir": row["output_dir"],
            "status": row["status"],
            "whisper_model": row["whisper_model"],
            "device": row["device"],
            "language": row["language"],
            "content_mode": row["content_mode"],
            "progress": float(row["progress"]),
            "source_title": row["source_title"] or "",
            "result_category": row["result_category"] or "未分类",
            "error": _safe_json_dict(row["error"]),
            "raw_path": row["raw_path"],
            "final_path": row["final_path"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "worker_id": row["worker_id"],
            "claimed_at": row["claimed_at"],
            "heartbeat_at": row["heartbeat_at"],
            "attempts": row["attempts"],
            "max_attempts": row["max_attempts"],
            "cancel_requested": bool(row["cancel_requested"]),
            "body_enabled_override": (
                bool(row["body_enabled_override"]) if row["body_enabled_override"] is not None else None
            ),
            "agent_level_override": row["agent_level_override"],
            "archived": bool(row["archived"]),
            "tags": _safe_json_tags(row["tags"]),
            "epoch": int(row["epoch"]),
        }
        try:
            metadata = json.loads(row["stage_metadata_json"])
        except (ValueError, TypeError):
            metadata = {}
        job.update(_stage_metadata(metadata if isinstance(metadata, dict) else {}))
        if "verify_status" in row.keys() and row["verify_status"] in ("done", "skipped"):
            job["verify_status"] = row["verify_status"]
        return job

    @staticmethod
    def _manifest_row(manifest: Manifest) -> dict:
        return {
            **manifest,
            "metadata_json": json.dumps(
                _manifest_metadata(manifest, strict=True), ensure_ascii=False,
            ),
        }

    @staticmethod
    def _row_to_manifest(row: sqlite3.Row) -> Manifest:
        manifest = {
            "job_id": row["job_id"],
            "source_path": row["source_path"],
            "source_sha256": row["source_sha256"],
            "backend": row["backend"],
            "model": row["model"],
            "language": row["language"],
            "duration_sec": row["duration_sec"],
            "raw_path": row["raw_path"],
            "final_path": row["final_path"],
            "content_mode": row["content_mode"],
            "prompt_version": row["prompt_version"],
            "created_at": row["created_at"],
        }
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
        except (IndexError, TypeError, json.JSONDecodeError):
            metadata = {}
        if isinstance(metadata, dict):
            manifest.update(_manifest_metadata(metadata))
        return manifest
