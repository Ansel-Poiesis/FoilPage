# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""UI-facing application service combining settings, media and queue stores."""
from __future__ import annotations

import logging
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from engine.library_location import is_link_or_reparse
from engine.media_store import ImportSummary, MediaStore, MediaStoreError, SCHEMA_VERSION as MEDIA_SCHEMA_VERSION
from engine.download_store import DownloadStore, DownloadStoreError, SCHEMA_VERSION as DOWNLOAD_SCHEMA_VERSION
from engine.queue_store import (
    QueueStateError, QueueStore, QueueStoreError, _source_paths_equivalent,
    SCHEMA_VERSION as QUEUE_SCHEMA_VERSION,
)
from engine.settings import SettingsStore, SettingsValidationError
from engine.agent_protocol import (
    AGENT_MAX_TEXT_BYTES, DocumentRevisionConflict, DocumentTooLargeError, DocumentUnavailableError,
    document_metadata, document_revision,
)

_LOG = logging.getLogger(__name__)


@dataclass
class QueueResult:
    created: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


class AppController:
    def __init__(self, settings_store: SettingsStore | None = None) -> None:
        self._settings_lock = threading.RLock()
        self.media_action_lock = threading.RLock()
        self.settings_store = settings_store or SettingsStore()
        from app.backup_restore import recover_interrupted_import
        recover_interrupted_import(self.settings_store)
        self.settings = self.settings_store.load()
        self._check_database_versions(self.settings["database_path"])
        from engine.library_location import (
            LibraryLocationError, bind_library_identity, mark_library_initialized, preflight_library,
        )
        preflight_library(self.settings_store, self.settings)
        if not self.settings.get("local_api_token"):
            self.settings["local_api_token"] = self.settings_store.ensure_local_api_token()
        self.settings_store.ensure_runtime_directories()
        self.media = MediaStore(self.settings["database_path"])
        self.queue = QueueStore(self.settings["database_path"])
        self.downloads = DownloadStore(self.settings["database_path"])
        db_setting = str(self.settings.get("database_path") or "")
        self._shared_db_connections = bool(
            db_setting and db_setting != ":memory:" and not db_setting.startswith("file::memory:")
        )
        try:
            library_id = bind_library_identity(
                self.settings["database_path"], self.settings.get("library_id", ""),
            )
            with self.settings_store.write_transaction():
                latest = self.settings_store.load()
                if (latest["database_path"] != self.settings["database_path"]
                        or latest.get("library_id") not in ("", library_id)):
                    raise LibraryLocationError("启动期间资料库已切换，请重新打开 FoilPage")
                if not latest.get("library_id"):
                    latest = self.settings_store.save({**latest, "library_id": library_id})
                self.settings = latest
                mark_library_initialized(self.settings_store)
                # Keep the baseline ordered with concurrent settings edits.
                self.settings_store.resource_history.observe(self.settings)
        except Exception:
            self.downloads.close()
            self.queue.close()
            self.media.close()
            raise
        from engine.agent_activity import AgentActivity
        self.agent_activity = AgentActivity(self.settings_store.base_dir / "agent-activity.json")
        from engine.product_events import ProductEvents
        self.product_events = ProductEvents(self.settings_store.base_dir / "product-notifications.json")
        from engine.video_catalog import VideoCatalog
        from engine.retention import FailedTaskRetention
        from engine.storage_slimmer import StorageRetentionScheduler
        self.video_catalog = VideoCatalog(self.media)
        self.failed_task_retention = FailedTaskRetention(self.settings["database_path"])
        self.storage_retention = StorageRetentionScheduler(self.settings_store.base_dir)
        self._work_enqueued_callback = None
        self._repair_legacy_root_paths()
        self._backfill_download_titles()
        self._recover_browser_downloads()

    def set_work_enqueued_callback(self, callback) -> None:
        self._work_enqueued_callback = callback

    def _emit_work_enqueued(self, kind: str = "transcription") -> None:
        callback = getattr(self, "_work_enqueued_callback", None)
        if callable(callback):
            try:
                callback(kind=kind)
            except Exception:
                _LOG.exception("work_enqueued callback failed")

    def _require_writable(self) -> None:
        if getattr(self, "_backup_restore_blocked", False):
            raise QueueStateError("备份恢复尚未完成，暂时不能修改资料；请重启应用完成恢复后再操作")

    @contextmanager
    def _writable_action(self):
        with self.media_action_lock:
            self._require_writable()
            yield

    @staticmethod
    def _check_database_versions(db_path: str) -> None:
        """Refuse any known future component before opening stores that can migrate it."""
        path = Path(db_path).expanduser().resolve()
        if not path.is_file():
            return
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        try:
            queue_version = connection.execute("PRAGMA user_version").fetchone()[0]
            if queue_version > QUEUE_SCHEMA_VERSION:
                raise QueueStoreError(
                    f"资料数据库版本 {queue_version} 高于当前支持版本 {QUEUE_SCHEMA_VERSION}，请更新 FoilPage 后再打开"
                )
            registered = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_schema'"
            ).fetchone()
            if not registered:
                return
            versions = dict(connection.execute("SELECT component, version FROM app_schema"))
            for component, supported, error_type in (
                ("media", MEDIA_SCHEMA_VERSION, MediaStoreError),
                ("downloads", DOWNLOAD_SCHEMA_VERSION, DownloadStoreError),
            ):
                version = versions.get(component, 0)
                if version > supported:
                    raise error_type(
                        f"{component} 资料库版本 {version} 高于当前支持版本 {supported}，请更新 FoilPage 后再打开"
                    )
        finally:
            connection.close()

    def _repair_legacy_root_paths(self) -> int:
        """Rewrite stale VideoToArticle -> FoilPage DB paths after in-place data-root rename.

        Only runs when ``base_dir`` is named ``FoilPage`` and the legacy sibling
        ``VideoToArticle`` either no longer exists or resolves to ``base_dir``.
        Never merges two independent libraries and never bumps ``updated_at``.
        """
        import json as _json
        from engine.settings import APP_DIRECTORY_NAME, LEGACY_APP_DIRECTORY_NAME

        base_dir = self.settings_store.base_dir.resolve()
        if base_dir.name != APP_DIRECTORY_NAME:
            return 0
        legacy_root = base_dir.parent / LEGACY_APP_DIRECTORY_NAME
        try:
            if legacy_root.exists() and legacy_root.resolve() != base_dir:
                return 0
        except OSError:
            return 0

        legacy_str = str(legacy_root)
        legacy_norm = os.path.normcase(legacy_str)
        legacy_prefix = legacy_norm + os.sep
        like_pattern = f"%{LEGACY_APP_DIRECTORY_NAME}%"

        def remap(value: object) -> str | None:
            if not isinstance(value, str) or not value:
                return None
            norm = os.path.normcase(value)
            if norm == legacy_norm:
                return str(base_dir)
            if not norm.startswith(legacy_prefix):
                return None
            suffix = value[len(legacy_str):].lstrip("\\/")
            return str(base_dir / suffix) if suffix else str(base_dir)

        repaired = 0
        # 1. jobs & manifests (queue connection)
        with self.queue._lock:
            qconn = self.queue._conn
            has_legacy_jobs = qconn.execute(
                "SELECT 1 FROM jobs WHERE output_dir LIKE ? OR raw_path LIKE ? OR final_path LIKE ? OR source_path LIKE ? LIMIT 1",
                (like_pattern, like_pattern, like_pattern, like_pattern),
            ).fetchone() is not None
            has_legacy_manifests = qconn.execute(
                "SELECT 1 FROM manifests WHERE raw_path LIKE ? OR final_path LIKE ? OR source_path LIKE ? OR metadata_json LIKE ? LIMIT 1",
                (like_pattern, like_pattern, like_pattern, like_pattern),
            ).fetchone() is not None
            if has_legacy_jobs or has_legacy_manifests:
                with qconn:
                    if has_legacy_jobs:
                        for row in qconn.execute(
                            "SELECT id, output_dir, raw_path, final_path, source_path FROM jobs "
                            "WHERE output_dir LIKE ? OR raw_path LIKE ? OR final_path LIKE ? OR source_path LIKE ?",
                            (like_pattern, like_pattern, like_pattern, like_pattern),
                        ).fetchall():
                            new_out = remap(row["output_dir"])
                            new_raw = remap(row["raw_path"])
                            new_final = remap(row["final_path"])
                            new_src = remap(row["source_path"])
                            if any(v is not None for v in (new_out, new_raw, new_final, new_src)):
                                qconn.execute(
                                    "UPDATE jobs SET output_dir=?, raw_path=?, final_path=?, source_path=? WHERE id=?",
                                    (
                                        new_out if new_out is not None else row["output_dir"],
                                        new_raw if new_raw is not None else row["raw_path"],
                                        new_final if new_final is not None else row["final_path"],
                                        new_src if new_src is not None else row["source_path"],
                                        row["id"],
                                    ),
                                )
                                repaired += 1
                    if has_legacy_manifests:
                        for row in qconn.execute(
                            "SELECT job_id, raw_path, final_path, source_path, metadata_json FROM manifests "
                            "WHERE raw_path LIKE ? OR final_path LIKE ? OR source_path LIKE ? OR metadata_json LIKE ?",
                            (like_pattern, like_pattern, like_pattern, like_pattern),
                        ).fetchall():
                            new_raw = remap(row["raw_path"])
                            new_final = remap(row["final_path"])
                            new_src = remap(row["source_path"])
                            raw_meta = row["metadata_json"]
                            meta_changed = False
                            new_meta_str = raw_meta
                            if isinstance(raw_meta, str) and LEGACY_APP_DIRECTORY_NAME in raw_meta:
                                try:
                                    meta = _json.loads(raw_meta)
                                except (ValueError, TypeError):
                                    meta = None
                                if isinstance(meta, dict):
                                    for key in ("segments_path", "translation_path", "translation_segments_path", "distill_path"):
                                        mapped = remap(meta.get(key))
                                        if mapped is not None:
                                            meta[key] = mapped
                                            meta_changed = True
                                    versions = meta.get("distill_versions")
                                    if isinstance(versions, list):
                                        for entry in versions:
                                            if isinstance(entry, dict):
                                                mapped = remap(entry.get("path"))
                                                if mapped is not None:
                                                    entry["path"] = mapped
                                                    meta_changed = True
                                    if meta_changed:
                                        new_meta_str = _json.dumps(meta, ensure_ascii=False)
                            if any(v is not None for v in (new_raw, new_final, new_src)) or meta_changed:
                                qconn.execute(
                                    "UPDATE manifests SET raw_path=?, final_path=?, source_path=?, metadata_json=? WHERE job_id=?",
                                    (
                                        new_raw if new_raw is not None else row["raw_path"],
                                        new_final if new_final is not None else row["final_path"],
                                        new_src if new_src is not None else row["source_path"],
                                        new_meta_str,
                                        row["job_id"],
                                    ),
                                )
                                repaired += 1

        # 2. download_jobs (downloads connection)
        with self.downloads._lock:
            dconn = self.downloads._conn
            has_legacy_dl = dconn.execute(
                "SELECT 1 FROM download_jobs WHERE downloaded_path LIKE ? OR cover_path LIKE ? OR options LIKE ? LIMIT 1",
                (like_pattern, like_pattern, like_pattern),
            ).fetchone() is not None
            if has_legacy_dl:
                with dconn:
                    for row in dconn.execute(
                        "SELECT id, downloaded_path, cover_path, options FROM download_jobs "
                        "WHERE downloaded_path LIKE ? OR cover_path LIKE ? OR options LIKE ?",
                        (like_pattern, like_pattern, like_pattern),
                    ).fetchall():
                        new_dl = remap(row["downloaded_path"])
                        new_cov = remap(row["cover_path"])
                        raw_opts = row["options"]
                        opts_changed = False
                        new_opts_str = raw_opts
                        if isinstance(raw_opts, str) and LEGACY_APP_DIRECTORY_NAME in raw_opts:
                            try:
                                opts = _json.loads(raw_opts)
                            except (ValueError, TypeError):
                                opts = None
                            if isinstance(opts, dict):
                                mapped = remap(opts.get("managed_download_root"))
                                if mapped is not None:
                                    opts["managed_download_root"] = mapped
                                    opts_changed = True
                                    new_opts_str = _json.dumps(opts, ensure_ascii=False)
                        if new_dl is not None or new_cov is not None or opts_changed:
                            dconn.execute(
                                "UPDATE download_jobs SET downloaded_path=?, cover_path=?, options=? WHERE id=?",
                                (
                                    new_dl if new_dl is not None else row["downloaded_path"],
                                    new_cov if new_cov is not None else row["cover_path"],
                                    new_opts_str,
                                    row["id"],
                                ),
                            )
                            repaired += 1

        # 3. media (media connection — respect UNIQUE canonical_path COLLATE NOCASE)
        with self.media._lock:
            mconn = self.media._conn
            has_legacy_media = mconn.execute(
                "SELECT 1 FROM media WHERE source_path LIKE ? OR canonical_path LIKE ? LIMIT 1",
                (like_pattern, like_pattern),
            ).fetchone() is not None
            if has_legacy_media:
                with mconn:
                    for row in mconn.execute(
                        "SELECT id, source_path, canonical_path FROM media WHERE source_path LIKE ? OR canonical_path LIKE ?",
                        (like_pattern, like_pattern),
                    ).fetchall():
                        new_src = remap(row["source_path"])
                        new_can = remap(row["canonical_path"])
                        if new_src is None and new_can is None:
                            continue
                        target_can = new_can if new_can is not None else row["canonical_path"]
                        conflict = mconn.execute(
                            "SELECT id FROM media WHERE canonical_path = ? AND id <> ? LIMIT 1",
                            (target_can, row["id"]),
                        ).fetchone()
                        if conflict is not None:
                            continue
                        mconn.execute(
                            "UPDATE media SET source_path=?, canonical_path=? WHERE id=?",
                            (
                                new_src if new_src is not None else row["source_path"],
                                target_can,
                                row["id"],
                            ),
                        )
                        repaired += 1

        if repaired:
            _LOG.info("已自动修复旧资料目录路径引用 (%s -> %s): %d 条记录", legacy_root, base_dir, repaired)
        return repaired

    def _backfill_download_titles(self) -> None:
        with self.queue._lock:
            rows = self.queue._conn.execute(
                """
                SELECT d.job_id, d.title
                  FROM download_jobs AS d
                  JOIN jobs AS j ON j.id = d.job_id
                 WHERE d.job_id IS NOT NULL AND d.job_id <> ''
                   AND d.title IS NOT NULL AND d.title <> ''
                   AND (j.source_title IS NULL OR j.source_title = '')
                 ORDER BY d.requested_at ASC, d.id ASC
                """
            ).fetchall()
        if not rows:
            return
        updates: dict[str, str] = {}
        for row in rows:
            clean = " ".join(str(row["title"] or "").replace("\x00", "").split()).strip()[:240]
            if clean:
                updates[row["job_id"]] = clean
        if not updates:
            return
        now = datetime.now().isoformat(timespec="seconds")
        with self.queue._write_transaction():
            self.queue._conn.executemany(
                "UPDATE jobs SET source_title=?, updated_at=? "
                "WHERE id=? AND (source_title IS NULL OR source_title='')",
                [(title, now, job_id) for job_id, title in updates.items()],
            )

    def _recover_browser_downloads(self) -> None:
        """Re-link completed browser downloads whose media or ASR rows were lost."""
        for item in self.downloads.recovery_candidates():
            try:
                self._recover_one_download(item)
            except Exception:
                continue

    def _recover_one_download(self, item: dict) -> None:
        if item.get("options", {}).get("video_library_removed"):
            return
        status = item["status"]
        linked_id = item.get("job_id")
        if status in ("imported", "queued", "transcribing"):
            if linked_id and self.queue.get_job(linked_id):
                return
        elif status == "done":
            if not bool(item["options"].get("transcribe_after_download", True)):
                return
            if linked_id and self.queue.get_job(linked_id):
                return
        else:
            return

        media_id = item.get("media_id")
        try:
            media = self.media.get_media(media_id) if media_id else None
        except Exception:
            media = None
        source_path = item.get("downloaded_path")
        if (media is None or media.get("missing")) and source_path and Path(source_path).is_file():
            imported = self.import_files([source_path], display_names=[item.get("title", "")])[0]
            media_id = imported.item["id"]
            media = imported.item
        if media is None or media.get("missing"):
            return
        source_path = media.get("source_path")
        if not source_path or not Path(source_path).is_file():
            return

        active = self._active_job_for_source(source_path)
        if not active:
            queued = self.enqueue_media([media_id])
            active = queued.created[0] if queued.created else self._active_job_for_source(source_path)
        if not active:
            return
        title = item.get("title", "").strip()
        if title:
            self.queue.set_source_title(active, title)
        self.downloads.transition(item["id"], "queued", media_id=media_id, job_id=active)

    def _active_job_for_source(self, source_path: str) -> str | None:
        for job in reversed(self.queue.list_jobs()):
            if job["source_path"] == source_path and job["status"] in (
                "queued", "running", "retryable", "done",
            ):
                return job["id"]
        return None

    def import_files(self, paths: list[str], *, display_names: list[str] | None = None):
        with self._writable_action():
            labels = display_names or []
            return [
                self.media.import_file(path, display_name=labels[index] if index < len(labels) else "")
                for index, path in enumerate(paths)
            ]

    def import_folder(self, path: str, *, recursive: bool = True) -> ImportSummary:
        with self._writable_action():
            return self.media.import_directory(path, recursive=recursive)

    def import_paths(self, paths, *, progress=None, cancel_event=None) -> ImportSummary:
        with self._writable_action():
            return self.media.import_paths(
                paths, progress=progress, cancel_event=cancel_event
            )

    def media_rows(self, *, query: str = "", media_type=None) -> list[dict]:
        latest: dict[str, dict] = {}
        for job in self.queue.list_jobs():
            latest[job["source_path"]] = job
        rows = []
        for item in self.media.list_media(query=query, media_type=media_type):
            row = dict(item)
            job = latest.get(item["source_path"])
            row["job_id"] = job["id"] if job else None
            row["job_status"] = job["status"] if job else "ready"
            rows.append(row)
        return rows

    def clear_media_library(self) -> int:
        """Clear imported-media records without touching source files or jobs."""
        with self._writable_action():
            return self.media.clear_media()

    def db_change_token(self) -> tuple[int, int, int] | None:
        """Lightweight SQLite change stamp across the three distinct DB connections.

        In SQLite WAL mode, PRAGMA data_version increments on every *other*
        connection after any committed write (local or external Worker/Agent).
        Reading all three distinct connections therefore detects every commit
        without scanning any tables. Returns None for in-memory or mocked stores.
        """
        if not getattr(self, "_shared_db_connections", False):
            return None
        stores = (self.queue, self.downloads, self.media)
        conns = [getattr(store, "_conn", None) for store in stores]
        if any(not isinstance(conn, sqlite3.Connection) for conn in conns):
            return None
        if len({id(conn) for conn in conns}) < 2:
            return None
        versions: list[int] = []
        for store, conn in zip(stores, conns):
            lock = getattr(store, "_lock", None)
            if lock is not None:
                with lock:
                    versions.append(int(conn.execute("PRAGMA data_version").fetchone()[0]))
            else:
                versions.append(int(conn.execute("PRAGMA data_version").fetchone()[0]))
        return (versions[0], versions[1], versions[2])

    @staticmethod
    def _assemble_job_rows(
        jobs: list[dict],
        media_items: list[dict],
        download_rows: list[dict],
        *,
        include_archived: bool = False,
    ) -> list[dict]:
        media_names = {
            item["source_path"]: Path(item["filename"]).stem
            for item in media_items
        }
        download_names = {
            item["job_id"]: item["title"]
            for item in download_rows
            if item.get("job_id") and item.get("title")
        }
        rows = []
        for job in jobs:
            if job.get("archived") and not include_archived:
                continue
            row = dict(job)
            row["display_title"] = (
                job.get("source_title") or download_names.get(job["id"])
                or media_names.get(job["source_path"])
                or Path(job["source_path"]).stem
            )
            rows.append(row)
        return rows

    def job_rows(self, include_archived: bool = False) -> list[dict]:
        """Return jobs with a stable human title, including pre-migration jobs.

        Archived jobs are hidden from the workbench by default; the library
        reads them via ``include_archived=True`` so cleared results survive.
        """
        return self._assemble_job_rows(
            self.queue.list_jobs(),
            self.media.list_media(),
            self.downloads.list(limit=None),
            include_archived=include_archived,
        )

    def task_rows(self, include_archived: bool = False) -> list[dict]:
        """Combine visible browser and transcription work without duplicate rows.

        ``linked_jobs`` is computed over every job (archived included) so a
        download row linked to an archived job is not shown standalone in the
        workbench; the job itself is skipped unless ``include_archived``.
        """
        rows: list[dict] = []
        all_jobs = self.queue.list_jobs()
        linked_jobs: set[str] = {job["id"] for job in all_jobs}
        # TASK-8.17：转写行从关联下载行继承封面（下载行被并入隐藏后，封面
        # 仍要在同一张任务卡上展示）。
        download_rows = self.downloads.list(limit=None)
        media_items = self.media.list_media()
        linked_downloads = {item["job_id"]: item for item in download_rows if item.get("job_id")}
        media_paths = {item["id"]: item["source_path"] for item in media_items}
        media_types = {item["source_path"]: item.get("media_type", "") for item in media_items}
        linked_covers = {
            item["job_id"]: item.get("cover_path")
            for item in download_rows
            if item.get("job_id") and item.get("cover_path")
        }
        for job in self._assemble_job_rows(
            all_jobs, media_items, download_rows, include_archived=include_archived
        ):
            row = dict(job)
            row["media_type"] = media_types.get(job["source_path"], "")
            linked = linked_downloads.get(job["id"])
            if linked:
                row["platform_hint"] = linked.get("platform_hint", "")
                matched = linked.get("downloaded_path") == job["source_path"]
                if matched:
                    row["downloaded_path"] = linked["downloaded_path"]
                if job.get("status") == "failed" and not (job.get("raw_path") or job.get("final_path")):
                    present = Path(job["source_path"]).is_file()
                    if matched or not present:
                        row["download_saved"] = present
                    row["can_keep_download"] = bool(
                        matched and present and media_paths.get(linked.get("media_id")) == job["source_path"]
                    )
                    row["local_asr_only"] = present and not row["can_keep_download"]
            row.update({
                "kind": "transcription",
                "task_id": job["id"],
                "source": "本地转写",
                "progress": float(job.get("progress", 0.0)),
                "result_category": job.get("result_category", "未分类"),
                "cover_path": linked_covers.get(job["id"]),
            })
            rows.append(row)
        for download in download_rows:
            if download.get("job_id") in linked_jobs:
                continue
            error = download.get("error") or {}
            retry_in_progress = (
                download["status"] in {"received", "resolving", "downloading"}
                or (download["status"] == "awaiting_browser"
                    and (error.get("diagnostic") or {}).get("fallback_pending"))
            )
            row = dict(download)
            row["media_type"] = media_types.get(download.get("downloaded_path"), "")
            row.update({
                "kind": "download",
                "task_id": download["id"],
                "source": "浏览器下载",
                "display_title": download.get("title") or download["url"],
                "result_category": "浏览器下载",
                "error": None if retry_in_progress or download["status"] == "done" else download.get("error"),
                "final_path": None,
                "raw_path": None,
            })
            rows.append(row)
        return rows

    def get_task_row(self, bare_job_id: str) -> dict | None:
        """Indexed single-task lookup matching the exact row shape of ``task_rows(include_archived=True)``."""
        if not isinstance(bare_job_id, str) or not bare_job_id:
            return None
        job = self.queue.get_job(bare_job_id)
        if job is not None:
            if hasattr(self.downloads, "get_by_job_id"):
                linked = self.downloads.get_by_job_id(job["id"])
            else:
                linked = next(
                    (d for d in self.downloads.list(limit=None) if d.get("job_id") == job["id"]),
                    None,
                )
            display_title = job.get("source_title") or (linked.get("title") if linked else "") or ""
            media_item = self.media.get_by_source_path(job["source_path"]) if hasattr(self.media, "get_by_source_path") else None
            if not display_title:
                if not hasattr(self.media, "get_by_source_path"):
                    media_item = next(
                        (m for m in self.media.list_media() if m["source_path"] == job["source_path"]),
                        None,
                    )
                display_title = (
                    Path(media_item["filename"]).stem if media_item else Path(job["source_path"]).stem
                )
            row = dict(job)
            row["media_type"] = (media_item or {}).get("media_type", "")
            row["display_title"] = display_title
            if linked:
                row["platform_hint"] = linked.get("platform_hint", "")
                matched = linked.get("downloaded_path") == job["source_path"]
                if matched:
                    row["downloaded_path"] = linked["downloaded_path"]
                if job.get("status") == "failed" and not (job.get("raw_path") or job.get("final_path")):
                    present = Path(job["source_path"]).is_file()
                    if matched or not present:
                        row["download_saved"] = present
                    linked_media_path = None
                    linked_media_id = linked.get("media_id")
                    if linked_media_id:
                        try:
                            linked_media_path = self.media.get_media(linked_media_id)["source_path"]
                        except MediaStoreError:
                            linked_media_path = None
                    row["can_keep_download"] = bool(
                        matched and present and linked_media_path == job["source_path"]
                    )
                    row["local_asr_only"] = present and not row["can_keep_download"]
            row.update({
                "kind": "transcription",
                "task_id": job["id"],
                "source": "本地转写",
                "progress": float(job.get("progress", 0.0)),
                "result_category": job.get("result_category", "未分类"),
                "cover_path": linked.get("cover_path") if linked and linked.get("cover_path") else None,
            })
            return row

        download = self.downloads.get(bare_job_id)
        if download is None:
            return None
        linked_job_id = download.get("job_id")
        if linked_job_id and self.queue.get_job(linked_job_id) is not None:
            return None
        error = download.get("error") or {}
        retry_in_progress = (
            download["status"] in {"received", "resolving", "downloading"}
            or (download["status"] == "awaiting_browser"
                and (error.get("diagnostic") or {}).get("fallback_pending"))
        )
        row = dict(download)
        path = download.get("downloaded_path")
        media_item = self.media.get_by_source_path(path) if path and hasattr(self.media, "get_by_source_path") else None
        row["media_type"] = (media_item or {}).get("media_type", "")
        row.update({
            "kind": "download",
            "task_id": download["id"],
            "source": "浏览器下载",
            "display_title": download.get("title") or download["url"],
            "result_category": "浏览器下载",
            "error": None if retry_in_progress or download["status"] == "done" else download.get("error"),
            "final_path": None,
            "raw_path": None,
        })
        return row

    def clear_completed(self, job_ids: set[str] | None = None) -> int:
        """Archive finished (done) jobs: hidden from the workbench, library keeps results.

        Only the queue record is flagged; text artifacts and source videos are
        left untouched, so library results and future re-transcription survive.
        """
        with self._writable_action():
            return self.queue.archive_completed_jobs(job_ids)

    def set_result_categories(self, job_ids: list[str], category: str) -> list[str]:
        with self._writable_action():
            if not job_ids:
                return []
            return self.queue._set_result_categories_returning(job_ids, category)

    def set_job_tags(self, job_id: str, tags: list[str]) -> list[str]:
        """Set the tag list for a single completed job; returns normalized tags."""
        with self._writable_action():
            return self.queue.set_tags(job_id, tags)

    def batch_update_tags(
        self,
        job_ids: list[str],
        *,
        add_tags: list[str] | None = None,
        remove_tags: list[str] | None = None,
        replace_tags: list[str] | None = None,
    ) -> tuple[dict[str, list[str]], list[str]]:
        """Atomically update tags across multiple completed jobs."""
        with self._writable_action():
            return self.queue.batch_update_tags(
                job_ids,
                add_tags=add_tags,
                remove_tags=remove_tags,
                replace_tags=replace_tags,
            )

    def _document_path(self, job_id: str, tab: str, version_id: str = "") -> Path:
        if tab not in ("final", "raw", "distill"):
            raise ValueError("仅整理稿、原始转写和精简稿可以编辑")
        job = self.queue.get_job(job_id)
        if job is None or job.get("status") != "done":
            raise QueueStateError("仅已完成任务可以编辑")
        if tab == "distill":
            manifest = self.queue.get_manifest(job_id) or {}
            value = None
            if manifest.get("distill_status") == "done":
                from app.distill_service import normalize_distill_versions
                versions = normalize_distill_versions(manifest)
                if version_id:
                    for entry in versions:
                        if entry.get("run_id") == version_id:
                            value = entry.get("path")
                            break
                    if not value:
                        raise DocumentUnavailableError("所选精简稿已不存在，请重新选择版本")
                else:
                    value = manifest.get("distill_path")
                    if (not value or not Path(str(value)).expanduser().is_file()) and versions:
                        value = versions[0].get("path")
        else:
            value = job.get("final_path" if tab == "final" else "raw_path")
        if not value or not self.settings.get("output_dir"):
            raise DocumentUnavailableError("文本文件不可用")
        path = Path(str(value)).expanduser()
        if (path.suffix.lower() not in {".md", ".txt"}
                or not self.is_available_job_output(job, path, self.settings["output_dir"])):
            raise DocumentUnavailableError("文本文件不可用")
        return path

    def read_document_text(self, job_id: str, tab: str = "final", *, version_id: str = "") -> dict:
        """Read a registered completed asset with the revision used by all editors."""
        with self.media_action_lock:
            path = self._document_path(job_id, tab, version_id=version_id)
            with path.open("rb") as stream:
                encoded = stream.read(AGENT_MAX_TEXT_BYTES + 1)
            if len(encoded) > AGENT_MAX_TEXT_BYTES:
                raise DocumentTooLargeError("文本过大，无法在应用内读取")
            text = encoded.decode("utf-8")
            rev_tab = f"{tab}:{version_id}" if (tab == "distill" and version_id) else tab
            return {"path": str(path), "size": len(encoded), "text": text,
                    "tab": tab, "revision": document_revision(job_id, rev_tab, encoded)}

    def read_document_metadata(self, job_id: str) -> dict:
        with self.media_action_lock:
            job = self.queue.get_job(job_id)
            if job is None or job.get("status") != "done":
                raise QueueStateError("仅已完成任务可以编辑文稿")
            return document_metadata(job)

    def update_document_metadata(
        self, job_id: str, *, expected_revision: str,
        title: str | None = None, tags: list[str] | None = None, category: str | None = None,
    ) -> dict:
        with self._writable_action():
            return self.queue.update_document_metadata(
                job_id, expected_revision=expected_revision, title=title, tags=tags, category=category,
            )

    def update_document_text(
        self, job_id: str, tab: str, text: str, *, expected_revision: str | None = None, version_id: str = "",
    ) -> dict:
        """Atomically update a completed Markdown asset owned by the output folder."""
        if tab not in ("final", "raw", "distill"):
            raise ValueError("仅整理稿、原始转写和精简稿可以编辑")
        if not isinstance(text, str):
            raise ValueError("文本格式无效")
        encoded = text.encode("utf-8")
        if len(encoded) > AGENT_MAX_TEXT_BYTES:
            raise DocumentTooLargeError("文本过大，无法在应用内保存")
        if isinstance(expected_revision, str) and not expected_revision.strip():
            raise DocumentRevisionConflict("")
        if expected_revision is not None and (
            not isinstance(expected_revision, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_revision)
        ):
            raise ValueError("文稿版本无效")
        from contextlib import nullcontext

        with self._writable_action():
            tx = self.queue._write_transaction() if hasattr(self.queue, "_write_transaction") else nullcontext()
            with tx:
                path = self._document_path(job_id, tab, version_id=version_id)
                if expected_revision is not None:
                    current = self.read_document_text(job_id, tab, version_id=version_id)
                    if current["revision"] != expected_revision:
                        raise DocumentRevisionConflict(current["revision"])
                self._atomic_write_text(path, text)
                if tab == "distill":
                    manifest = self.queue.get_manifest(job_id)
                    if isinstance(manifest, dict):
                        from app.distill_service import count_effective_chars
                        new_chars = count_effective_chars(text)
                        target_norm = os.path.normcase(os.path.abspath(str(path)))
                        versions = manifest.get("distill_versions")
                        updated_manifest = False
                        if isinstance(versions, list):
                            for entry in versions:
                                if not isinstance(entry, dict):
                                    continue
                                entry_match = (
                                    (version_id and entry.get("run_id") == version_id)
                                    or (entry.get("path") and os.path.normcase(os.path.abspath(os.path.expanduser(str(entry["path"])))) == target_norm)
                                )
                                if entry_match:
                                    entry["actual_chars"] = new_chars
                                    updated_manifest = True
                        active_distill_path = manifest.get("distill_path")
                        matches_active = (
                            not version_id
                            or version_id == manifest.get("distill_run_id")
                            or (
                                active_distill_path
                                and os.path.normcase(os.path.abspath(os.path.expanduser(str(active_distill_path)))) == target_norm
                            )
                        )
                        if matches_active and manifest.get("distill_actual_chars") != new_chars:
                            manifest["distill_actual_chars"] = new_chars
                            updated_manifest = True
                        if updated_manifest:
                            self.queue.replace_manifest(manifest)
                # Hash the committed bytes: Windows text mode may normalize CRLF.
                committed = self.read_document_text(job_id, tab, version_id=version_id)
                return {"path": str(path), "size": committed["size"], "revision": committed["revision"]}

    @staticmethod
    def _atomic_write_text(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", delete=False,
            dir=path.parent, prefix=f".{path.stem}-", suffix=".tmp",
        ) as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
            temp_path = Path(stream.name)
        try:
            temp_path.replace(path)
        finally:
            if temp_path.exists():
                temp_path.unlink(missing_ok=True)

    # ------------------------------------------------------------ 文件清理
    def _is_within(self, path: Path, root: Path) -> bool:
        try:
            path.resolve().relative_to(root.resolve())
            return True
        except ValueError:
            return False

    @staticmethod
    def _has_reparse_between(path: Path, root: Path) -> bool:
        from engine.trash import is_reparse_or_symlink

        resolved_root = root.resolve()
        cursor = path
        seen: set[str] = set()
        while True:
            key = os.path.normcase(str(cursor))
            if key in seen:
                break
            seen.add(key)
            if is_reparse_or_symlink(cursor):
                return True
            try:
                if cursor.resolve() == resolved_root:
                    break
            except OSError:
                return True
            parent = cursor.parent
            if parent == cursor:
                break
            cursor = parent
        return False

    def _safe_remove_downloaded_source(
        self,
        path_value: object,
        *,
        download_root: Path | None = None,
        exclude_job_id: str | None = None,
        exclude_download_id: str | None = None,
        is_cover: bool = False,
    ) -> bool:
        """删除 FoilPage 托管下载目录内的源文件副本；外部导入与共享引用文件绝不删除。

        图集任务的产物是任务子目录（TASK-8.18），同样只在下载目录内整目录移除。
        """
        if not path_value:
            return True
        from engine.trash import remove_path

        recycle = bool(self.settings.get("delete_to_recycle_bin", True))
        try:
            raw_path = Path(str(path_value)).expanduser().absolute()
            root = (download_root if download_root is not None else Path(self.settings.get("download_dir", "")).expanduser()).resolve()
            if self._has_reparse_between(raw_path, root):
                return True
            path = raw_path.resolve()
            if not (self._is_within(path, root) and path != root):
                return True  # Not inside managed download root.
            if not (path.is_dir() or path.is_file()):
                return True
            if not is_cover:
                target_norm = os.path.normcase(str(path))
                for job in self.queue.list_jobs():
                    if exclude_job_id and job.get("id") == exclude_job_id:
                        continue
                    sp = job.get("source_path")
                    if sp and os.path.normcase(str(Path(str(sp)).expanduser().resolve())) == target_norm:
                        return True  # Still referenced by another job.
                for dl in self.downloads.list(limit=None):
                    dp = dl.get("downloaded_path")
                    if dp and os.path.normcase(str(Path(str(dp)).expanduser().resolve())) == target_norm:
                        if exclude_download_id and dl.get("id") == exclude_download_id:
                            continue
                        if exclude_job_id and dl.get("job_id") == exclude_job_id:
                            continue
                        return True  # Still referenced by another download record.
            return remove_path(path, use_recycle_bin=recycle)
        except (OSError, RuntimeError, ValueError):
            return False

    def _purge_job_output_dir(self, job: dict) -> bool:
        """删除该任务在输出根下的产物文件夹（raw / final / manifest json / 文章）。

        job.output_dir 记录的是输出根目录，实际产物位于 ``<output_dir>/<job_id>``；
        只删除该 job 自己的子目录，绝不触碰输出根或其他任务。
        """
        from engine.trash import remove_path

        try:
            target = self._job_output_directory(job)
            return not target.exists() or remove_path(
                target, use_recycle_bin=bool(self.settings.get("delete_to_recycle_bin", True)),
            )
        except (OSError, RuntimeError, ValueError):
            return False

    def _purge_job_files(self, job: dict, *, download_root: Path | None = None) -> bool:
        # Remove regenerable/derived outputs first so a locked output dir never orphans a deleted video.
        if not self._purge_job_output_dir(job):
            return False
        return self._safe_remove_downloaded_source(
            job.get("source_path"),
            download_root=download_root,
            exclude_job_id=job.get("id"),
        )

    def _purge_download_files(self, download: dict, download_root: Path) -> bool:
        # Remove regenerable cover thumbnail first so a cover lock never leaves the main video deleted.
        if not self._safe_remove_downloaded_source(
            download.get("cover_path"),
            download_root=download_root,
            exclude_download_id=download.get("id"),
            is_cover=True,
        ):
            return False
        return self._safe_remove_downloaded_source(
            download.get("downloaded_path"),
            download_root=download_root,
            exclude_download_id=download.get("id"),
            exclude_job_id=download.get("job_id"),
        )

    def purge_orphan_output(self, path_value: object) -> bool:
        with self._writable_action():
            from app.data_health import purge_orphan

            return purge_orphan(self, path_value, output=True)

    def purge_orphan_download(self, path_value: object) -> bool:
        with self._writable_action():
            from app.data_health import purge_orphan

            return purge_orphan(self, path_value, output=False)

    # ------------------------------------------------------------ 缓存清理
    @staticmethod
    def _dir_size(path: Path) -> int:
        return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())

    def _cache_candidates(self) -> list[Path]:
        """可再生的缓存候选：转写/下载临时残留与日志轮转备份。

        仅匹配本应用命名前缀；最近 1 小时内修改的目录视为可能正在使用，跳过。
        """
        now = time.time()
        candidates: list[Path] = []
        temp_root = Path(tempfile.gettempdir())
        for pattern in ("v2a_*", ".resolve-*"):
            candidates.extend(temp_root.glob(pattern))
        download_root = Path(self.settings["download_dir"]).expanduser()
        for pattern in (".direct-media-*", ".download-*"):
            candidates.extend(download_root.glob(pattern))
        log_dir = Path(self.settings_store.base_dir) / "logs"
        if log_dir.is_dir():
            for item in log_dir.iterdir():
                if item.is_file() and re.fullmatch(r".+\.log\.\d+", item.name):
                    candidates.append(item)
        from engine.trash import is_reparse_or_symlink

        fresh: list[Path] = []
        for item in candidates:
            if is_reparse_or_symlink(item):
                continue
            try:
                latest_mtime = item.stat().st_mtime
                if item.is_dir():
                    for child in item.rglob("*"):
                        if is_reparse_or_symlink(child):
                            continue
                        try:
                            cm = child.stat().st_mtime
                            if cm > latest_mtime:
                                latest_mtime = cm
                        except OSError:
                            continue
                if (now - latest_mtime) < 3600:
                    continue
            except OSError:
                continue
            fresh.append(item)
        return fresh

    def cache_status(self) -> dict:
        """缓存占用统计：可安全清理的临时/日志大小与模型缓存大小。"""
        cleanable = 0
        for item in self._cache_candidates():
            try:
                cleanable += self._dir_size(item) if item.is_dir() else item.stat().st_size
            except OSError:
                continue
        model_bytes = 0
        try:
            from engine.model_manager import ModelManager
            manager = ModelManager(
                self.settings.get("model_dir", "") or None,
                endpoint=self.settings.get("hf_endpoint", ""),
            )
            model_bytes = sum(state.bytes_on_disk for state in manager.list_models(verify=False))
        except Exception:
            pass
        return {
            "ok": True,
            "cleanable_bytes": cleanable,
            "model_bytes": model_bytes,
        }

    def cleanup_cache(self) -> dict:
        """清理可再生的缓存（临时残留与日志备份）；绝不触碰用户数据。"""
        with self._writable_action():
            freed = 0
            removed: list[str] = []
            for item in self._cache_candidates():
                try:
                    if item.is_dir():
                        size = self._dir_size(item)
                        shutil.rmtree(item, ignore_errors=True)
                    elif item.is_file():
                        size = item.stat().st_size
                        item.unlink(missing_ok=True)
                    else:
                        continue
                    if not item.exists():
                        freed += size
                        removed.append(str(item))
                except OSError:
                    continue
            return {"ok": True, "freed_bytes": freed, "removed": removed}

    def delete_texts(self, job_ids: list[str], *, force: bool = True, older_than: float | None = None) -> list[str]:
        """删除文本和过程文件，保留任务、数据库 manifest、媒体及下载登记。

        ``force`` remains accepted for existing callers, but never bypasses
        the active-worker guard for text-only deletion.
        """
        def remove_files(job, manifest):
            # Recheck the latest committed revision inside the queue's writer transaction.
            if older_than is not None:
                from engine.storage_slimmer import document_modified_at

                if document_modified_at(job, manifest) > older_than:
                    raise QueueStateError("文稿已有更新，已跳过自动清理")
            return self._remove_job_text_outputs(job, manifest)

        deleted: list[str] = []
        with self._writable_action():
            for job_id in dict.fromkeys(job_ids):
                try:
                    if self.queue.clear_text_outputs(job_id, remove_files=remove_files):
                        deleted.append(job_id)
                except (QueueStoreError, OSError, ValueError) as exc:
                    _LOG.warning("delete_texts skipped %s: %s", job_id, exc)
                    continue
        return deleted

    @staticmethod
    def _job_output_directory(job: dict) -> Path:
        recorded_root = Path(job.get("output_dir") or "").expanduser()
        job_id = job.get("id") or ""
        if not recorded_root.is_absolute() or not re.fullmatch(r"[a-f0-9]{12}", job_id):
            raise ValueError("文本产物目录不可用")
        job_dir = recorded_root.resolve() / job_id
        if job_dir.is_symlink() or job_dir.resolve() != job_dir or job_dir.exists() and not job_dir.is_dir():
            raise ValueError("文本产物目录不可用")
        return job_dir

    @staticmethod
    def is_available_job_output(job: dict, path: Path, output_root: str | Path) -> bool:
        """Resolve current and recorded output locations consistently for every reader."""
        try:
            if is_link_or_reparse(path) or not path.is_file():
                return False
            root = Path(output_root).expanduser() if output_root else None
            in_current_root = (root is not None and not is_link_or_reparse(root) and root.is_dir()
                               and path.resolve().is_relative_to(root.resolve()))
            return in_current_root or AppController.is_recorded_job_output(job, path)
        except (OSError, ValueError, RuntimeError):
            return False

    @staticmethod
    def is_recorded_job_output(job: dict, path: Path) -> bool:
        """Allow registered artifacts in an exact job folder after the output setting changes."""
        try:
            return not is_link_or_reparse(path) and path.resolve().parent == AppController._job_output_directory(job)
        except (OSError, ValueError, RuntimeError):
            return False

    @staticmethod
    def _job_text_paths(job: dict, manifest: dict | None, job_dir: Path) -> set[Path]:
        from app.translation_service import translation_paths

        source = Path(job["source_path"]).expanduser().resolve()

        def owned_file(value: str, extensions: set[str]) -> Path:
            candidate = Path(value).expanduser()
            if is_link_or_reparse(candidate):
                raise ValueError("文本产物路径不可用")
            path = candidate.resolve()
            if path.parent != job_dir or path.suffix.lower() not in extensions:
                raise ValueError("文本产物路径不可用")
            if path.exists() and not path.is_file():
                raise ValueError("文本产物路径不可用")
            if path == source:
                raise ValueError("文本产物路径不可用")
            return path

        def segments_file(value: str) -> Path:
            path = owned_file(value, {".json"})
            if not path.name.endswith("_segments.json"):
                raise ValueError("字幕产物路径不可用")
            return path

        assets: set[Path] = set()
        raw_stems: set[str] = set()
        final_stems: set[str] = set()
        for record in (job, manifest or {}):
            for key in ("raw_path", "final_path"):
                if record.get(key):
                    path = owned_file(record[key], {".md", ".txt"})
                    assets.add(path)
                    if key == "raw_path":
                        raw_stems.add(path.stem.removesuffix("_raw"))
                    else:
                        final_stems.add(path.stem)
                    # Agent replaces final_path with a classified article, but
                    # the engine's initial final copy is still a text artifact.
                    if key == "raw_path" and path.stem.endswith("_raw"):
                        base = path.stem.removesuffix("_raw")
                        for suffix in (".md", ".txt"):
                            assets.add(owned_file(str(job_dir / (base + suffix)), {suffix}))
        if manifest and manifest.get("segments_path"):
            assets.add(segments_file(manifest["segments_path"]))
        if manifest:
            for key, extensions in (
                ("translation_path", {".md"}),
                ("translation_segments_path", {".json"}),
                ("distill_path", {".md"}),
            ):
                if manifest.get(key):
                    assets.add(owned_file(manifest[key], extensions))
            for entry in manifest.get("distill_versions") or ():
                if isinstance(entry, dict) and entry.get("path"):
                    assets.add(owned_file(entry["path"], {".md"}))

        for stem in raw_stems or final_stems:
            for suffix in (".srt", ".vtt"):
                assets.add(owned_file(str(job_dir / (stem + suffix)), {suffix}))
            assets.add(segments_file(str(job_dir / (stem + "_segments.json"))))
            # A portable restore can retain stale absolute paths in this sidecar.
            # Its filename is generated, and its contents never authorize deletion.
            assets.add(owned_file(str(job_dir / (stem + "_manifest.json")), {".json"}))
            for language in ("zh", "en"):
                article, segments = translation_paths(job_dir / (stem + "_raw.md"), language)
                assets.add(owned_file(str(article), {".md"}))
                assets.add(owned_file(str(segments), {".json"}))
            if job_dir.is_dir():
                generated_translation = re.compile(
                    re.escape(stem) + r"_译文_(?:zh|en)(?:\.(?:[a-f0-9]{24}|[a-f0-9]{32}))?\.(?:md|segments\.json)"
                )
                generated_distill = re.compile(
                    re.escape(stem) + r"_精简(?:\.(?:[a-f0-9]{24}|[a-f0-9]{32}))?\.md"
                )
                for path in job_dir.iterdir():
                    if generated_translation.fullmatch(path.name):
                        assets.add(owned_file(str(path), {".md", ".json"}))
                    elif generated_distill.fullmatch(path.name):
                        assets.add(owned_file(str(path), {".md"}))
        if assets and job_dir.is_dir():
            stems = {path.stem for path in assets}
            for path in job_dir.iterdir():
                if re.fullmatch(r".+\.foilpage-(?:[a-f0-9]{24}|[a-f0-9]{32})\.md", path.name):
                    assets.add(owned_file(str(path), {".md"}))
                temp = re.fullmatch(r"\.(.+)-[a-z0-9_]{8}\.tmp", path.name)
                if temp and temp[1] in stems:
                    assets.add(owned_file(str(path), {".tmp"}))
        return {path for path in assets if path.is_file()}

    @contextmanager
    def _stage_library_removal(self, job_id: str, job_dir: Path, assets: set[Path]):
        """Restore staged files if the database or an earlier move fails."""
        import stat as _stat
        from engine.trash import remove_path

        recycle = bool(self.settings.get("delete_to_recycle_bin", True))
        stages: dict[Path, Path] = {}
        moved: list[tuple[Path, Path]] = []

        def _force_unlink_staged(staged_file: Path) -> None:
            try:
                staged_file.unlink(missing_ok=True)
            except PermissionError:
                try:
                    os.chmod(staged_file, _stat.S_IWRITE)
                except OSError:
                    pass
                staged_file.unlink(missing_ok=True)

        try:
            for path in sorted(assets):
                if path.parent not in stages:
                    stages[path.parent] = Path(tempfile.mkdtemp(prefix=".text-delete-", dir=path.parent))
                backup = stages[path.parent] / path.name
                path.replace(backup)
                moved.append((path, backup))
            if recycle:
                # Retain a rollback backup until SQLite commits. Small text/metadata files use
                # an independent copy so rollback never leaves a shared-inode ghost in $Recycle.Bin
                # and exFAT/FAT32 volumes without hardlink support work cleanly.
                for path, backup in moved:
                    if path.suffix.lower() == ".tmp":
                        continue
                    size_bytes = backup.stat().st_size
                    if size_bytes <= 16 * 1024 * 1024:
                        shutil.copy2(backup, path)
                    else:
                        try:
                            path.hardlink_to(backup)
                        except OSError:
                            shutil.copy2(backup, path)
                    if not remove_path(path, use_recycle_bin=True):
                        raise OSError("无法移入回收站")
            yield
        except BaseException:
            failed = []
            for path, backup in reversed(moved):
                try:
                    if path.exists():
                        if path.samefile(backup):
                            _force_unlink_staged(backup)
                        else:
                            # Recycled copy failed before removal left an independent copy at path.
                            _force_unlink_staged(path)
                            backup.replace(path)
                    else:
                        backup.replace(path)
                except OSError:
                    failed.append(path.name)
            if failed:
                _LOG.error("文本删除回滚未完成，已保留恢复暂存（任务 %s）", job_id)
                raise QueueStoreError("文本恢复未完成，请保留任务目录并重试")
            for stage in stages.values():
                stage.rmdir()
            raise
        else:
            for stage in stages.values():
                try:
                    for backup in stage.iterdir():
                        _force_unlink_staged(backup)
                    stage.rmdir()
                except OSError:
                    # This name distinguishes committed debris from a failed rollback.
                    try:
                        stage.rename(stage.with_name(f".deletion-cache-{job_id}-{uuid.uuid4().hex}"))
                    except OSError:
                        pass
                    _LOG.warning("删除暂存尚未清理（任务 %s）", job_id)
            try:
                job_dir.rmdir()
            except OSError:
                pass  # Other files in the job directory belong to the user.

    def _remove_job_text_outputs(self, job: dict, manifest: dict | None):
        job_dir = self._job_output_directory(job)
        return self._stage_library_removal(job["id"], job_dir, self._job_text_paths(job, manifest, job_dir))

    def delete_library_items(self, job_ids: list[str], *, remove_records: bool) -> list[str]:
        """Remove a library item's files and managed media, optionally its task record."""
        from functools import partial

        removed: list[str] = []
        stage = partial(self._remove_library_item_files, remove_record=remove_records)
        with self._writable_action():
            for job_id in dict.fromkeys(job_ids):
                try:
                    if self.queue.remove_library_outputs(job_id, remove_record=remove_records, stage=stage):
                        removed.append(job_id)
                except (QueueStoreError, OSError, ValueError) as exc:
                    _LOG.warning("delete_library_items skipped %s: %s", job_id, exc)
                    continue
        return removed

    @contextmanager
    def _remove_library_item_files(self, db, job: dict, manifest: dict | None, *, remove_record: bool):
        job_dir = self._job_output_directory(job)
        assets = self._job_text_paths(job, manifest, job_dir)
        related, media, owned_files, shared_job = self._library_media_to_remove(db, job)
        with self._stage_library_removal(job["id"], job_dir, assets | owned_files):
            if media is not None:
                db.execute("DELETE FROM media WHERE id=?", (media["id"],))
                for row in db.execute("SELECT id, downloaded_path, cover_path FROM download_jobs WHERE media_id=?",
                                      (media["id"],)).fetchall():
                    if row["downloaded_path"] and _source_paths_equivalent(row["downloaded_path"], job["source_path"]):
                        cover_removed = bool(
                            row["cover_path"]
                            and any(_source_paths_equivalent(row["cover_path"], str(owned)) for owned in owned_files)
                        )
                        db.execute("UPDATE download_jobs SET media_id=NULL, downloaded_path=NULL, cover_path=? WHERE id=?",
                                   (None if cover_removed else row["cover_path"], row["id"]))
                    else:
                        db.execute("UPDATE download_jobs SET media_id=NULL WHERE id=?", (row["id"],))
            if remove_record:
                for row in related:
                    if shared_job and row.get("downloaded_path") and _source_paths_equivalent(
                        row["downloaded_path"], job["source_path"],
                    ):
                        db.execute("UPDATE download_jobs SET job_id=? WHERE id=?", (shared_job, row["id"]))
                        continue
                    db.execute("DELETE FROM download_jobs WHERE id=?", (row["id"],))
            yield

    def is_managed_download(
        self, path: Path, media, row: dict, *,
        resolved_roots: tuple[Path, ...] | None = None,
        path_resolved: Path | None = None,
        root_cache: dict[str, Path] | None = None,
    ) -> bool:
        """Check that a download registration still owns this exact local media path."""
        if row.get("media_id") != media["id"] or not row.get("downloaded_path"):
            return False
        options = row.get("options") or {}
        expected = options.get("download_content_sha256") or media.get("original_content_sha256")
        if not (expected and expected == media["content_sha256"]):
            return False
        registered = Path(row["downloaded_path"]).expanduser().absolute()
        if registered != path:
            return False
        if path_resolved is None:
            if path.is_symlink() or path.resolve() != path:
                return False
        elif path_resolved != path:
            return False
        roots: list[Path] = (
            list(resolved_roots)
            if resolved_roots is not None
            else [
                Path(self.settings["download_dir"]).expanduser().resolve(),
                (Path(self.settings_store.base_dir) / "downloads").expanduser().resolve(),
            ]
        )
        raw_managed = options.get("managed_download_root")
        if raw_managed:
            key = str(raw_managed)
            if root_cache is not None:
                resolved = root_cache.get(key)
                if resolved is None:
                    resolved = Path(key).expanduser().resolve()
                    root_cache[key] = resolved
                roots.append(resolved)
            else:
                roots.append(Path(key).expanduser().resolve())
        if options.get("mode") == "browser" and path.parent.name == "FoilPage":
            parent_key = str(path.parent)
            if root_cache is not None:
                resolved_parent = root_cache.get(parent_key)
                if resolved_parent is None:
                    resolved_parent = path.parent.expanduser().resolve()
                    root_cache[parent_key] = resolved_parent
                roots.append(resolved_parent)
            else:
                roots.append(path.parent.expanduser().resolve())
        parents = path.parents
        return any(root in parents for root in roots)

    def _library_media_to_remove(self, db, job: dict):
        from engine.media_store import media_file_matches_record
        from engine.trash import is_reparse_or_symlink

        source = Path(job["source_path"]).expanduser().absolute()
        try:
            resolved_source = source.resolve()
        except (OSError, RuntimeError, ValueError):
            resolved_source = source
        source_str = str(source)
        related = [
            DownloadStore._from_row(row)
            for row in db.execute("SELECT * FROM download_jobs WHERE job_id=?", (job["id"],))
        ]
        terminal = {"done", "failed", "cancelled"}
        if any(row["status"] not in terminal for row in related):
            raise QueueStateError("视频仍在处理，请稍后再删除")

        # Indexed sibling-job check via idx_jobs_source_status instead of scanning all jobs.
        source_candidates = list(dict.fromkeys((job["source_path"], source_str, str(resolved_source))))
        s_marks = ",".join("?" for _ in source_candidates)
        shared_row = db.execute(
            f"SELECT id FROM jobs WHERE source_path IN ({s_marks}) AND id<>? "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (*source_candidates, job["id"]),
        ).fetchone()
        shared_job = shared_row["id"] if shared_row is not None else None
        if shared_job is not None:
            return related, None, set(), shared_job

        # Collect candidate download rows via indexed lookups only:
        # 1) job_id-linked downloads, 2) media_id-linked downloads, 3) active downloads.
        candidate_by_id: dict[str, dict] = {row["id"]: row for row in related}
        canonical = os.path.normcase(str(resolved_source))
        media_by_path = db.execute(
            "SELECT * FROM media WHERE canonical_path=?", (canonical,)
        ).fetchone()
        if media_by_path is not None:
            for row in db.execute("SELECT * FROM download_jobs WHERE media_id=?", (media_by_path["id"],)):
                item = DownloadStore._from_row(row)
                candidate_by_id.setdefault(item["id"], item)
        for row in db.execute(
            "SELECT * FROM download_jobs WHERE downloaded_path IS NOT NULL "
            "AND status NOT IN ('done', 'failed', 'cancelled')"
        ):
            item = DownloadStore._from_row(row)
            candidate_by_id.setdefault(item["id"], item)

        registrations = [
            row for row in candidate_by_id.values()
            if row.get("downloaded_path") and _source_paths_equivalent(row["downloaded_path"], source_str)
        ]
        if any(row["status"] not in terminal for row in registrations):
            return related, None, set(), None
        for row in registrations:
            if not row.get("media_id"):
                continue
            if media_by_path is not None and media_by_path["id"] == row["media_id"]:
                media = media_by_path
            else:
                media = db.execute("SELECT * FROM media WHERE id=?", (row["media_id"],)).fetchone()
            media_dict = dict(media) if media is not None else None
            if (media_dict is None or not _source_paths_equivalent(media_dict["source_path"], source_str)
                    or not self.is_managed_download(source, media_dict, row)):
                continue
            if source.exists() and (not source.is_file() or not media_file_matches_record(source, media_dict)):
                continue
            cover = source.with_suffix(".jpg")
            owned_files = {source} if source.is_file() else set()
            if (row.get("cover_path") and _source_paths_equivalent(row["cover_path"], str(cover))
                    and cover.is_file() and not is_reparse_or_symlink(cover)):
                owned_files.add(cover)
            return related, media, owned_files, None
        return related, None, set(), None

    def delete_files(self, job_ids: list[str]) -> list[str]:
        """删除文件：移除文本产物文件夹与下载目录内视频，保留数据库记录。"""
        with self._writable_action():
            return self._delete_files_locked(job_ids)

    def _delete_files_locked(self, job_ids: list[str]) -> list[str]:
        download_root = Path(self.settings.get("download_dir", "")).expanduser().resolve()
        purged: list[str] = []
        for job_id in job_ids:
            job = self.queue.get_job(job_id)
            if job is None:
                continue
            if job["status"] in {"done", "failed", "cancelled"}:
                purged.extend(self.delete_library_items([job_id], remove_records=False))
            elif self._purge_job_files(job, download_root=download_root):
                purged.append(job_id)
        return purged

    def delete_tasks(self, job_ids: list[str], *, force: bool = True) -> list[str]:
        """删除任务记录，并连同转写产物文件夹与 FoilPage 下载目录内的源文件一并移除。"""
        with self._writable_action():
            return self._delete_tasks_locked(job_ids, force=force)

    def _delete_tasks_locked(self, job_ids: list[str], *, force: bool = True) -> list[str]:
        download_root = Path(self.settings.get("download_dir", "")).expanduser().resolve()
        deleted: list[str] = []
        for job_id in dict.fromkeys(job_ids):
            try:
                job = self.queue.get_job(job_id)
                if job is None:
                    continue
                if job["status"] in {"done", "failed", "cancelled"}:
                    # Reuse the transactional library removal for completed assets.
                    deleted.extend(self.delete_library_items([job_id], remove_records=True))
                    continue
                if force and self._purge_job_files(job, download_root=download_root) and self.queue.delete_job(job_id, force=True):
                    deleted.append(job_id)
            except QueueStoreError:
                continue
        # 浏览器下载行若已关联到被删任务，一并移除，避免出现幻影任务。
        if deleted:
            removed_ids = set(deleted)
            for download in self.downloads.list(limit=None):
                if download.get("job_id") in removed_ids:
                    try:
                        if self._purge_download_files(download, download_root):
                            self.downloads.delete(download["id"], force=True)
                    except Exception:
                        continue
        return deleted

    def delete_download_tasks(self, download_ids: list[str], *, force: bool = True) -> list[str]:
        """删除下载任务记录，并连同 FoilPage 下载目录内的文件一并移除。"""
        with self._writable_action():
            download_root = Path(self.settings.get("download_dir", "")).expanduser().resolve()
            deleted: list[str] = []
            for download_id in download_ids:
                try:
                    download = self.downloads.get(download_id)
                    if not download or not force and download["status"] not in {"done", "failed", "cancelled"}:
                        continue
                    if self._purge_download_files(download, download_root) and self.downloads.delete(download_id, force=force):
                        deleted.append(download_id)
                except Exception:
                    continue
            return deleted

    def delete_download_files(self, download_ids: list[str]) -> list[str]:
        """仅删除下载文件（视频），保留下载记录。"""
        with self._writable_action():
            download_root = Path(self.settings.get("download_dir", "")).expanduser().resolve()
            purged: list[str] = []
            for download_id in download_ids:
                try:
                    download = self.downloads.get(download_id)
                    if download is not None and self._purge_download_files(download, download_root):
                        purged.append(download_id)
                except Exception:
                    continue
            return purged

    def remove_missing_video_records(self) -> int:
        """Remove stale missing video records from media index while keeping jobs and texts."""
        with self._writable_action():
            videos = self.media.list_media(media_type="video")
            grouped = self.downloads.by_media(item["id"] for item in videos)
            active_sources = {
                os.path.normcase(os.path.abspath(os.path.expanduser(str(job["source_path"]))))
                for job in self.queue.list_jobs()
                if job.get("status") in ("queued", "running", "retryable") and job.get("source_path")
            }
            for ap in self.downloads.active_paths():
                active_sources.add(os.path.normcase(os.path.abspath(os.path.expanduser(str(ap)))))
            removed = 0
            terminal = {"done", "failed", "cancelled"}
            for item in videos:
                source = Path(item["source_path"]).expanduser().absolute()
                if source.is_file() or os.path.normcase(str(source)) in active_sources:
                    continue
                related = grouped.get(item["id"], [])
                if any(row.get("status") not in terminal for row in related):
                    continue
                try:
                    self.media.delete_media(item["id"])
                except (OSError, ValueError, MediaStoreError):
                    continue
                removed += 1
                for row in related:
                    try:
                        self.downloads.transition(
                            row["id"], row["status"],
                            media_id=None,
                            downloaded_path=row.get("downloaded_path"),
                            options={**row["options"], "video_library_removed": True},
                        )
                    except Exception:
                        continue
            return removed

    def delete_task_videos_only(
        self,
        job_ids: list[str],
        download_ids: list[str] | None = None,
        *,
        busy_media_ids: set[str] | frozenset[str] = frozenset(),
    ) -> dict:
        """Delete only FoilPage-managed video/audio files for selected tasks while keeping jobs and texts."""
        from engine.media_store import media_file_matches_record
        from engine.trash import is_reparse_or_symlink, remove_path

        recycle = bool(self.settings.get("delete_to_recycle_bin", True))
        terminal = {"done", "failed", "cancelled"}
        removed_ids: list[str] = []
        skipped = 0
        freed_bytes = 0
        recycled = 0
        with self._writable_action():
            all_jobs = self.queue.list_jobs()
            active_sources = {
                os.path.normcase(os.path.abspath(os.path.expanduser(str(j["source_path"]))))
                for j in all_jobs
                if j.get("status") in ("queued", "running", "retryable") and j.get("source_path")
            }
            for ap in self.downloads.active_paths():
                active_sources.add(os.path.normcase(os.path.abspath(os.path.expanduser(str(ap)))))
            all_downloads = self.downloads.list(limit=None)
            resolved_roots = (
                Path(self.settings["download_dir"]).expanduser().resolve(),
                (Path(self.settings_store.base_dir) / "downloads").expanduser().resolve(),
            )
            root_cache: dict[str, Path] = {}
            by_job = {j["id"]: j for j in all_jobs}
            by_dl = {d["id"]: d for d in all_downloads}
            dls_by_job: dict[str, list[dict]] = {}
            dls_by_media: dict[str, list[dict]] = {}
            for d in all_downloads:
                if d.get("job_id"):
                    dls_by_job.setdefault(d["job_id"], []).append(d)
                if d.get("media_id"):
                    dls_by_media.setdefault(d["media_id"], []).append(d)

            def _remove_managed_for_media(media_id: str, fallback_rows: list[dict], task_key: str) -> bool:
                nonlocal freed_bytes, recycled
                if media_id in busy_media_ids:
                    return False
                try:
                    media = self.media.get_media(media_id)
                except MediaStoreError:
                    return False
                # Always inspect EVERY download row referencing this media_id so active downloads
                # or sibling records are never missed or left dangling.
                related_rows = dls_by_media.get(media_id) or fallback_rows
                source_path = Path(media["source_path"]).expanduser().absolute()
                if os.path.normcase(str(source_path)) in active_sources:
                    return False
                if any(r.get("status") not in terminal for r in related_rows):
                    return False
                if not source_path.is_file() or is_reparse_or_symlink(source_path):
                    return False
                try:
                    resolved = source_path.resolve()
                except OSError:
                    return False
                if resolved != source_path:
                    return False
                owned = any(
                    self.is_managed_download(
                        source_path, media, row,
                        resolved_roots=resolved_roots,
                        path_resolved=resolved,
                        root_cache=root_cache,
                    )
                    for row in related_rows
                )
                if not owned or not media_file_matches_record(source_path, media):
                    return False
                size = source_path.stat().st_size
                if not remove_path(source_path, use_recycle_bin=recycle):
                    return False
                self.media.delete_media(media["id"])
                for row in related_rows:
                    try:
                        self.downloads.transition(
                            row["id"], row["status"],
                            media_id=None, downloaded_path=None,
                            options={**row["options"], "video_library_removed": True},
                        )
                    except Exception:
                        continue
                if recycle:
                    recycled += 1
                else:
                    freed_bytes += size
                removed_ids.append(task_key)
                return True

            seen_media: set[str] = set()
            for jid in dict.fromkeys(job_ids or ()):
                job = by_job.get(jid)
                if job is None or job.get("status") not in terminal:
                    skipped += 1
                    continue
                related = dls_by_job.get(jid, [])
                media_id = next((r.get("media_id") for r in related if r.get("media_id")), None)
                if not media_id:
                    norm = os.path.normcase(os.path.abspath(os.path.expanduser(str(job["source_path"]))))
                    for d in all_downloads:
                        if d.get("media_id") and d.get("downloaded_path"):
                            if os.path.normcase(os.path.abspath(os.path.expanduser(str(d["downloaded_path"])))) == norm:
                                media_id = d["media_id"]
                                related = dls_by_media.get(media_id, [d])
                                break
                if not media_id or media_id in seen_media:
                    skipped += 1
                    continue
                if _remove_managed_for_media(media_id, related, f"job:{jid}"):
                    seen_media.add(media_id)
                else:
                    skipped += 1

            for did in dict.fromkeys(download_ids or ()):
                dl = by_dl.get(did)
                if dl is None or dl.get("status") not in terminal:
                    skipped += 1
                    continue
                media_id = dl.get("media_id")
                if not media_id or media_id in seen_media:
                    skipped += 1
                    continue
                if _remove_managed_for_media(media_id, dls_by_media.get(media_id, [dl]), f"dl:{did}"):
                    seen_media.add(media_id)
                else:
                    skipped += 1

        return {
            "ok": True,
            "removed": removed_ids,
            "skipped": skipped,
            "recycled": recycled,
            "freed_bytes": freed_bytes,
        }

    def clean_failed_and_cancelled_tasks(self, task_ids: set[str] | None = None) -> dict:
        """Remove terminal records in the confirmed scope, never their files.

        None is the legacy whole-library operation. An explicit empty selection
        must never fall back to it, even when every confirmed row has changed.
        """
        # Both stores share one library. Take the SQLite writer before reading
        # candidates so a worker finishing a retry cannot lose its result.
        with self._writable_action(), self.queue._write_transaction():
            db = self.queue._conn
            removed_jobs = {
                row["id"] for row in db.execute(
                    "SELECT id, archived FROM jobs WHERE status IN ('failed', 'cancelled')"
                )
                if task_ids is None or (not row["archived"] and "job:" + row["id"] in task_ids)
            }
            # Only records are in scope. Keep source files and generated text.
            if removed_jobs:
                db.executemany("DELETE FROM manifests WHERE job_id=?", ((jid,) for jid in removed_jobs))
                deleted = db.executemany(
                    "DELETE FROM jobs WHERE id=? AND status IN ('failed', 'cancelled')",
                    ((jid,) for jid in removed_jobs),
                )
                if deleted.rowcount != len(removed_jobs):
                    raise QueueStateError("任务状态已变化，请刷新后重试")

            # Check surviving links in this transaction. Deleting download rows
            # fires the browser receipt trigger and cascades in the same commit.
            removed_dls = [
                (row["id"], row["job_id"]) for row in db.execute(
                    "SELECT id, job_id FROM download_jobs AS d WHERE status IN ('failed', 'cancelled') "
                    "AND NOT EXISTS (SELECT 1 FROM jobs WHERE id=d.job_id)"
                )
                if task_ids is None or "dl:" + row["id"] in task_ids or row["job_id"] in removed_jobs
            ]
            if removed_dls:
                deleted = db.executemany(
                    "DELETE FROM download_jobs WHERE id=? AND status IN ('failed', 'cancelled')",
                    ((did,) for did, _ in removed_dls),
                )
                if deleted.rowcount != len(removed_dls):
                    raise DownloadStoreError("下载状态已变化，请刷新后重试")
            return {
                "ok": True,
                "removed": len(removed_jobs) + len(removed_dls),
                "removed_visible": len(removed_jobs) + sum(jid not in removed_jobs for _, jid in removed_dls),
                "removed_jobs": len(removed_jobs),
                "removed_downloads": len(removed_dls),
            }

    def clean_empty_shell_jobs(self) -> int:
        """Remove completed jobs whose generated text files no longer exist on disk."""
        with self._writable_action():
            configured_out = Path(str(self.settings.get("output_dir") or "")).expanduser()
            # Never wipe library records when an external/removable output_dir is offline.
            if not configured_out.is_dir():
                return 0
            jobs = self.queue.list_jobs("done")
            if not jobs:
                return 0
            manifests = self.queue.list_manifests()
            dir_cache: dict[str, bool] = {}
            doomed_ids: list[str] = []
            for job in jobs:
                job_out = str(job.get("output_dir") or "").strip()
                if job_out:
                    out_root_ok = dir_cache.get(job_out)
                    if out_root_ok is None:
                        out_root_ok = Path(job_out).expanduser().is_dir()
                        dir_cache[job_out] = out_root_ok
                    if not out_root_ok:
                        continue
                manifest = manifests.get(job["id"]) or {}
                candidate_paths: list[str] = []
                for record in (job, manifest):
                    for key in ("final_path", "raw_path", "distill_path", "translation_path"):
                        val = record.get(key)
                        if isinstance(val, str) and val.strip():
                            candidate_paths.append(val)
                for entry in manifest.get("distill_versions") or ():
                    if isinstance(entry, dict) and isinstance(entry.get("path"), str) and entry["path"].strip():
                        candidate_paths.append(entry["path"])
                if any(Path(p).expanduser().is_file() for p in candidate_paths):
                    continue
                doomed_ids.append(job["id"])
            if not doomed_ids:
                return 0
            removed = 0
            with self.queue._write_transaction():
                db = self.queue._conn
                for start in range(0, len(doomed_ids), 500):
                    batch = doomed_ids[start:start + 500]
                    marks = ",".join("?" for _ in batch)
                    confirmed = [
                        row[0]
                        for row in db.execute(
                            f"SELECT id FROM jobs WHERE status='done' AND id IN ({marks})",
                            batch,
                        )
                    ]
                    if not confirmed:
                        continue
                    c_marks = ",".join("?" for _ in confirmed)
                    db.execute(f"DELETE FROM manifests WHERE job_id IN ({c_marks})", confirmed)
                    cursor = db.execute(
                        f"DELETE FROM jobs WHERE status='done' AND id IN ({c_marks})",
                        confirmed,
                    )
                    removed += cursor.rowcount
            return removed

    def resolve_failed_transcription(self, job_id: str, *, retry: bool) -> str:
        """Acknowledge the saved media or retry local ASR without any AI stages."""
        from engine.media_store import media_file_matches_record

        enqueued = False
        with self._writable_action():
            previous = self.queue.get_job(job_id)
            if not previous or previous.get("status") != "failed" or previous.get("archived"):
                raise ValueError("任务状态已改变，请刷新后重试")
            source = previous["source_path"]
            item = next((row for row in self.downloads.list(limit=None)
                         if row.get("job_id") == job_id and row.get("downloaded_path") == source), None)
            if not item or not item.get("media_id"):
                raise ValueError("未找到已完成的下载记录")
            media = self.media.get_media(item["media_id"])
            path = Path(source)
            expected = item["options"].get("download_content_sha256") or media.get("original_content_sha256")
            if (media["source_path"] != source or not path.is_file() or path.is_symlink()
                    or not expected or media["content_sha256"] != expected
                    or not media_file_matches_record(path, {"size_bytes": media["size_bytes"], "content_sha256": expected})):
                raise ValueError("下载文件已移走或替换，请先核对原文件")
            replacement = self._new_transcription_job(previous, "raw", "") if retry else None
            self.downloads.resolve_failed_transcription(item["id"], job_id, source, media["id"], replacement, expected_hash=expected)
            if replacement:
                enqueued = True
                selected = "job:" + replacement["id"]
            else:
                selected = "dl:" + item["id"]
        if enqueued:
            self._emit_work_enqueued("transcription")
        return selected

    def queue_download_for_transcription(self, download_id: str) -> QueueResult:
        with self._writable_action():
            result = self._queue_download_for_transcription_locked(download_id)
        if result.created:
            self._emit_work_enqueued("transcription")
        return result

    def _queue_download_for_transcription_locked(self, download_id: str) -> QueueResult:
        """Promote a completed browser download without downloading it again."""
        result = QueueResult()
        download = self.downloads.get(download_id)
        if (
            not download
            or download.get("status") != "done"
            or download.get("job_id")
            or not download.get("media_id")
        ):
            result.skipped.append(download_id)
            return result

        media = self.media.get_media(download["media_id"])
        if not media or media.get("missing"):
            result.skipped.append(download_id)
            return result

        result = self._enqueue_media_locked([download["media_id"]])
        linked_id = result.created[0] if result.created else None
        if not linked_id:
            source_path = media["source_path"]
            for job in reversed(self.queue.list_jobs()):
                if job["source_path"] == source_path and job["status"] in (
                    "queued", "running", "retryable", "done",
                ):
                    linked_id = job["id"]
                    break
        if not linked_id:
            result.skipped.append(download_id)
            return result

        title = download.get("title", "").strip()
        if title:
            self.queue.set_source_title(linked_id, title)
        self.downloads.transition(download_id, "queued", job_id=linked_id)
        return result

    def enqueue_media(self, media_ids: list[str]) -> QueueResult:
        with self._writable_action():
            result = self._enqueue_media_locked(media_ids)
        if result.created:
            self._emit_work_enqueued("transcription")
        return result

    def _enqueue_media_locked(self, media_ids: list[str]) -> QueueResult:
        result = QueueResult()
        for media_id in media_ids:
            item = self.media.get_media(media_id)
            if item["missing"]:
                result.skipped.append(media_id)
                continue
            now = datetime.now().isoformat(timespec="seconds")
            job_id = uuid.uuid4().hex[:12]
            created = self.queue.enqueue_if_idle({
                "id": job_id,
                "source_path": item["source_path"],
                "output_dir": self.settings["output_dir"],
                "status": "queued",
                "whisper_model": self.settings["whisper_model"],
                "device": self.settings["device"],
                "language": self.settings["language"],
                "content_mode": "raw",
                "source_title": Path(item["filename"]).stem,
                "created_at": now,
                "updated_at": now,
                "max_attempts": self.settings["max_attempts"],
            })
            if created:
                result.created.append(job_id)
            else:
                result.skipped.append(media_id)
        return result

    def cancel_jobs(self, job_ids: list[str]) -> None:
        with self._writable_action():
            for job_id in job_ids:
                self.queue.request_cancel(job_id)

    def cancel_download_tasks(self, download_ids: list[str]) -> list[str]:
        """Request cancellation for browser work that has not reached ASR."""
        with self._writable_action():
            cancelled: list[str] = []
            for download_id in download_ids:
                try:
                    self.downloads.request_cancel(download_id)
                    cancelled.append(download_id)
                except Exception:
                    continue
            return cancelled

    def retry_download_tasks(self, download_ids: list[str]) -> list[str]:
        """Return recoverable browser downloads to the receiving state."""
        with self._writable_action():
            retried: list[str] = []
            for download_id in download_ids:
                try:
                    self.downloads.retry(download_id)
                    retried.append(download_id)
                except Exception:
                    continue
            return retried

    def requeue_jobs(self, job_ids: list[str]) -> list[str]:
        with self._writable_action():
            requeued = self._requeue_jobs_locked(job_ids)
        if requeued:
            self._emit_work_enqueued("transcription")
        return requeued

    def _requeue_jobs_locked(self, job_ids: list[str]) -> list[str]:
        requeued = []
        for job_id in job_ids:
            try:
                self.queue.requeue(job_id)
                requeued.append(job_id)
            except QueueStateError:
                continue
        return requeued

    RETRANSCRIBE_MODES = ("default", "raw", "article")

    def retranscribe_jobs(self, job_ids: list[str], *, mode: str = "default",
                          editing_level: str = "") -> QueueResult:
        if mode not in self.RETRANSCRIBE_MODES:
            raise ValueError(f"未知的重新转写模式: {mode}")
        if editing_level and editing_level not in ("auto", "light", "balanced", "structured", "rewrite"):
            raise ValueError(f"未知的整理力度: {editing_level}")
        with self._writable_action():
            result = self._retranscribe_jobs_locked(job_ids, mode=mode, editing_level=editing_level)
        if result.created:
            self._emit_work_enqueued("transcription")
        return result

    def _retranscribe_jobs_locked(self, job_ids: list[str], *, mode: str = "default",
                                   editing_level: str = "") -> QueueResult:
        """Create fresh queued jobs for terminal work using current settings.

        mode（TASK-8.24，先生 2026-10-25）：default=沿用全局 Agent 设置；
        raw=仅原稿（本次不跑 AI 整理）；article=原稿＋AI 整理稿。后两者经
        body_enabled_override 按单任务覆盖，不再受全局开关牵制。
        """
        result = QueueResult()
        for previous_id in job_ids:
            previous = self.queue.get_job(previous_id)
            if previous is None or previous["status"] not in (
                "done", "failed", "retryable", "cancelled",
            ):
                result.skipped.append(previous_id)
                continue
            source = previous["source_path"]
            if not Path(source).is_file():
                result.skipped.append(previous_id)
                continue
            replacement = self._new_transcription_job(previous, mode, editing_level)
            if self.queue.enqueue_if_idle(replacement):
                result.created.append(replacement["id"])
            else:
                result.skipped.append(previous_id)
        return result

    def _new_transcription_job(self, previous: dict, mode: str, editing_level: str) -> dict:
        now = datetime.now().isoformat(timespec="seconds")
        return {
            "id": uuid.uuid4().hex[:12],
            "source_path": previous["source_path"],
            "output_dir": self.settings["output_dir"],
            "status": "queued",
            "whisper_model": self.settings["whisper_model"],
            "device": self.settings["device"],
            "language": self.settings["language"],
            "content_mode": "article" if mode == "article" else "raw",
            "source_title": previous.get("source_title", "") or Path(previous["source_path"]).stem,
            "created_at": now,
            "updated_at": now,
            "max_attempts": self.settings["max_attempts"],
            **({"body_enabled_override": mode != "raw"} if mode != "default" else {}),
            **({"agent_level_override": editing_level} if editing_level else {}),
        }

    def save_settings(self, changes: dict, *, source: str = "local") -> dict:
        with self._writable_action():
            with self._settings_lock:
                # R11：字段白名单——未知键不落盘，避免配置被污染（旧配置读取不受影响）
                allowed = set(self.settings_store.defaults().keys())
                changes = {k: v for k, v in (changes or {}).items() if k in allowed}
                if any(key in changes and changes[key] != self.settings.get(key)
                       for key in ("library_id", "database_path")):
                    raise SettingsValidationError("资料库身份和数据库位置不能通过普通设置更改，请使用资料恢复入口")
                self.settings = self.settings_store.update(_source=source, **changes)
                return self.settings

    def has_pending_transcription(self) -> bool:
        """Return True if any queued/retryable/running transcription job exists."""
        try:
            conn = getattr(self.queue, "_conn", None)
            lock = getattr(self.queue, "_lock", None)
            if isinstance(conn, sqlite3.Connection):
                sql = "SELECT 1 FROM jobs WHERE status IN ('queued', 'running', 'retryable') LIMIT 1"
                if lock is not None:
                    with lock:
                        return conn.execute(sql).fetchone() is not None
                return conn.execute(sql).fetchone() is not None
        except Exception:
            pass
        return any(
            job.get("status") in ("queued", "running", "retryable")
            for job in self.queue.list_jobs()
        )

    def has_active_downloads(self) -> bool:
        """Return True if any in-flight download row exists."""
        active = ("received", "resolving", "downloading", "awaiting_browser", "imported")
        try:
            conn = getattr(self.downloads, "_conn", None)
            lock = getattr(self.downloads, "_lock", None)
            if isinstance(conn, sqlite3.Connection):
                sql = (
                    "SELECT 1 FROM download_jobs "
                    "WHERE status IN ('received', 'resolving', 'downloading', 'awaiting_browser', 'imported') "
                    "LIMIT 1"
                )
                if lock is not None:
                    with lock:
                        return conn.execute(sql).fetchone() is not None
                return conn.execute(sql).fetchone() is not None
        except Exception:
            pass
        return bool(self.downloads.list(active, limit=1))

    def reclaim_memory(self) -> dict[str, int]:
        """Clear in-memory document index, run one WAL checkpoint, and shrink SQLite caches."""
        doc_index = getattr(self, "_document_index", None)
        clear_index = getattr(doc_index, "clear", None)
        if callable(clear_index):
            try:
                clear_index()
            except Exception:
                pass
        reclaimed = 0
        checkpointed = 0
        seen: set[int] = set()
        shared = bool(getattr(self, "_shared_db_connections", False))
        checkpoint_store = None
        for store in (self.queue, self.downloads, self.media):
            conn = getattr(store, "_conn", None)
            if not isinstance(conn, sqlite3.Connection) or id(conn) in seen:
                continue
            seen.add(id(conn))
            lock = getattr(store, "_lock", None)
            try:
                if lock is not None:
                    with lock:
                        if shared and checkpointed == 0:
                            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
                            checkpointed = 1
                            checkpoint_store = store
                        conn.execute("PRAGMA shrink_memory")
                        reclaimed += 1
                else:
                    if shared and checkpointed == 0:
                        conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
                        checkpointed = 1
                        checkpoint_store = store
                    conn.execute("PRAGMA shrink_memory")
                    reclaimed += 1
            except sqlite3.Error:
                continue
        if shared and checkpoint_store is not None:
            db_setting = str(self.settings.get("database_path") or "").strip()
            if db_setting:
                wal_path = Path(str(Path(db_setting).expanduser()) + "-wal")
                try:
                    wal_size = wal_path.stat().st_size if wal_path.is_file() else 0
                except OSError:
                    wal_size = 0
                if (
                    wal_size > 4 * 1024 * 1024
                    and not self.has_pending_transcription()
                    and not self.has_active_downloads()
                ):
                    conn = getattr(checkpoint_store, "_conn", None)
                    lock = getattr(checkpoint_store, "_lock", None)
                    try:
                        if isinstance(conn, sqlite3.Connection):
                            if lock is not None:
                                with lock:
                                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                            else:
                                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    except sqlite3.Error:
                        pass
        return {"connections_reclaimed": reclaimed, "wal_checkpointed": checkpointed}

    def close(self, *, lock_timeout: float = 2.0) -> None:
        if not self.video_catalog.close(timeout=5):
            _LOG.warning("Video index is still stopping; leave its owned stores open until process shutdown")
            return
        lock = getattr(self, "media_action_lock", None)
        acquired = False
        if lock is not None:
            acquired = lock.acquire(timeout=max(0.0, float(lock_timeout)))
            if not acquired:
                _LOG.warning("Media action is still running; leave shared stores open until process shutdown")
                return
        try:
            self.downloads.close()
            self.queue.close()
            self.media.close()
        finally:
            if acquired and lock is not None:
                lock.release()
