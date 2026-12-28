# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Durable receipts for desktop translation and article-processing runs.

Only public progress and input fingerprints are stored, never model credentials
or document contents. A new user attempt receives a new operation identity;
calls within that attempt retain it. The desktop owns execution, so an unfinished
receipt on its next startup is interrupted and must be explicitly retried.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone


def _is_memory_db(db_path: str) -> bool:
    raw = str(db_path or "").strip()
    return raw in ("", ":memory:") or ":memory:" in raw or "mode=memory" in raw


def _safe_state_json(raw: object) -> dict | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


class PostprocessStore:
    def __init__(self, db_path: str = ":memory:", *, busy_timeout_ms: int = 5000) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        timeout_ms = max(0, int(busy_timeout_ms))
        self._conn = sqlite3.connect(db_path, check_same_thread=False, timeout=timeout_ms / 1000)
        try:
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA foreign_keys=ON")
            fk_row = self._conn.execute("PRAGMA foreign_keys").fetchone()
            if fk_row is None or int(fk_row[0]) != 1:
                raise RuntimeError("SQLite 外键约束未启用")
            self._enable_wal(timeout_ms)
            self.ensure_schema()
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
                            raise RuntimeError(f"SQLite WAL 模式未生效: {mode!r}")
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
            has_table = self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='postprocess_runs'"
            ).fetchone()
            if has_table is None:
                return False
            indexes = {
                row[0] for row in self._conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' "
                    "AND name IN ('idx_postprocess_subject', 'idx_postprocess_kind_status')"
                )
            }
            return indexes == {"idx_postprocess_subject", "idx_postprocess_kind_status"}
        finally:
            self._conn.rollback()

    def ensure_schema(self) -> None:
        """A restored older archive can legitimately lack desktop receipts."""
        with self._lock:
            if self._schema_is_current():
                return
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                self._conn.execute("""CREATE TABLE IF NOT EXISTS postprocess_runs (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL UNIQUE,
                kind TEXT NOT NULL,
                subject TEXT NOT NULL,
                status TEXT NOT NULL,
                state_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")
                self._conn.execute("""CREATE INDEX IF NOT EXISTS idx_postprocess_subject
                ON postprocess_runs(kind,subject,sequence)""")
                self._conn.execute("""CREATE INDEX IF NOT EXISTS idx_postprocess_kind_status
                ON postprocess_runs(kind,status)""")

    def start(self, kind: str, subject: str, state: dict) -> dict:
        value = {**state, "run_id": secrets.token_hex(12), "running": True, "status": "running"}
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO postprocess_runs(run_id,kind,subject,status,state_json,updated_at) VALUES(?,?,?,?,?,?)",
                (value["run_id"], kind, subject, "running", json.dumps(value, ensure_ascii=False), self._now()),
            )
        return value

    @staticmethod
    def validate_database(connection: sqlite3.Connection) -> None:
        """Validate optional imported receipts before replacing the live set."""
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='postprocess_runs'"
        ).fetchone():
            return
        try:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(postprocess_runs)")}
            if not {"sequence", "run_id", "kind", "subject", "status", "state_json", "updated_at"} <= columns:
                raise ValueError("invalid receipt columns")
            for run_id, kind, subject, status, payload in connection.execute(
                "SELECT run_id,kind,subject,status,state_json FROM postprocess_runs"
            ):
                state = json.loads(payload)
                if (not isinstance(state, dict) or kind not in {"translation", "batch", "distill", "verify"}
                        or not isinstance(run_id, str) or len(run_id) != 24
                        or any(char not in "0123456789abcdef" for char in run_id)
                        or not isinstance(subject, str) or status not in {"running", "done", "failed"}
                        or state.get("run_id") != run_id or state.get("status") != status
                        or type(state.get("running")) is not bool
                        or state["running"] != (status == "running")):
                    raise ValueError("invalid receipt state")
                for key in ("task_id", "direction", "source_revision", "source_tab", "prompt_version",
                            "error", "message", "code", "lang", "mode", "profile", "verdict", "summary", "checked_at"):
                    if key in state and not isinstance(state[key], str):
                        raise ValueError("invalid receipt text")
                for key in ("task_ids", "processed_ids", "failed_ids", "errors"):
                    if key in state and (not isinstance(state[key], list)
                                         or any(not isinstance(value, str) for value in state[key])):
                        raise ValueError("invalid receipt list")
                for key in ("done", "failed", "skipped", "target_chars", "score", "issue_count"):
                    if key in state and (type(state[key]) is not int or state[key] < 0):
                        raise ValueError("invalid receipt count")
        except (ValueError, TypeError, sqlite3.DatabaseError) as exc:
            raise ValueError("备份中的后台处理记录损坏，导入已中止") from exc

    def freeze(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA query_only=ON")

    def update(self, run_id: str, **changes) -> dict:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._conn.execute("SELECT * FROM postprocess_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise ValueError("后台处理记录不存在")
            base = _safe_state_json(row["state_json"]) or {}
            value = {**base, **changes, "run_id": run_id}
            self._conn.execute(
                "UPDATE postprocess_runs SET status=?,state_json=?,updated_at=? WHERE run_id=?",
                (value["status"], json.dumps(value, ensure_ascii=False), self._now(), run_id),
            )
            return value

    def latest(self, kind: str, subject: str | None = None) -> dict | None:
        with self._lock:
            query = "SELECT state_json FROM postprocess_runs WHERE kind=?"
            args = [kind]
            if subject is not None:
                query += " AND subject=?"
                args.append(subject)
            row = self._conn.execute(query + " ORDER BY sequence DESC LIMIT 1", args).fetchone()
            return _safe_state_json(row["state_json"]) if row else None

    def unfinished(self, kind: str) -> list[dict]:
        with self._lock:
            items: list[dict] = []
            for row in self._conn.execute(
                "SELECT subject,state_json FROM postprocess_runs WHERE kind=? AND status='running'", (kind,)
            ):
                parsed = _safe_state_json(row["state_json"])
                if parsed is not None:
                    items.append({"subject": row["subject"], **parsed})
            return items

    def interrupt_running(self) -> None:
        """Called at desktop startup/shutdown; never silently reissue a paid call."""
        with self._lock:
            if self._conn.execute(
                "SELECT 1 FROM postprocess_runs WHERE status='running' LIMIT 1"
            ).fetchone() is None:
                return
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                rows = self._conn.execute("SELECT * FROM postprocess_runs WHERE status='running'").fetchall()
                for row in rows:
                    state = _safe_state_json(row["state_json"]) or {"run_id": row["run_id"]}
                    state.update(running=False, status="failed", code="interrupted", retryable=True)
                    message = "上次处理已中断，可重新执行；已完成的资料保留"
                    if row["kind"] in ("translation", "distill", "verify"):
                        state["error"] = message
                    else:
                        pending = [value for value in state.get("task_ids", [])
                                   if value not in state.get("processed_ids", [])]
                        state.update(message=message, errors=[message],
                                     failed_ids=state.get("failed_ids", []) + pending,
                                     failed=state.get("failed", 0) + len(pending))
                    self._conn.execute(
                        "UPDATE postprocess_runs SET status='failed',state_json=?,updated_at=? WHERE run_id=?",
                        (json.dumps(state, ensure_ascii=False), self._now(), row["run_id"]),
                    )

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="microseconds")

    def close(self) -> None:
        with self._lock:
            self._conn.close()
