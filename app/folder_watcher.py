# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Zero-thread auto-watch folder poller for hands-free local media ingestion.

Runs inside the existing desktop maintenance loop (no extra OS threads). A new
media file must remain unchanged in size and mtime across two consecutive polls
before being imported and enqueued, preventing premature reads of in-progress
screen recordings or file copies.
"""
from __future__ import annotations

import logging
import os
import stat
import time
from pathlib import Path
from typing import Callable, Mapping

from engine.downloader import MEDIA_EXTENSIONS
from engine.library_location import has_link_or_reparse_ancestor, is_unc_or_device_path

log = logging.getLogger("shengjian.desktop")

_TEMP_SUFFIXES = (".part", ".tmp", ".crdownload", ".download", ".partial")
_MAX_FILES_PER_SCAN = 200


class FolderWatcher:
    """Stateless-disk, stability-gated watch-folder importer."""

    def __init__(self, *, poll_interval_seconds: float = 15.0) -> None:
        self.poll_interval_seconds = max(1.0, float(poll_interval_seconds))
        self._last_poll_at = 0.0
        self._watched_dir = ""
        self._pending: dict[str, tuple[int, int]] = {}
        self._seen_paths: set[str] = set()

    def reset(self) -> None:
        self._pending.clear()
        self._seen_paths.clear()
        self._watched_dir = ""

    def poll_if_due(
        self,
        controller: object,
        settings: Mapping[str, object],
        *,
        on_enqueued: Callable[[], None] | None = None,
        now: float | None = None,
    ) -> int:
        """Scan ``auto_watch_dir`` when enabled and due; return newly queued job count."""
        if not settings.get("auto_watch_enabled"):
            if self._pending or self._watched_dir:
                self.reset()
            return 0
        raw_dir = str(settings.get("auto_watch_dir") or "").strip()
        if not raw_dir:
            if self._pending or self._watched_dir:
                self.reset()
            return 0

        clock = time.monotonic() if now is None else float(now)
        if self._last_poll_at > 0.0 and (clock - self._last_poll_at) < self.poll_interval_seconds:
            return 0
        self._last_poll_at = clock

        if "\x00" in raw_dir or is_unc_or_device_path(raw_dir):
            return 0
        watch_path = Path(raw_dir).expanduser()
        if has_link_or_reparse_ancestor(watch_path) or not watch_path.is_dir():
            return 0
        resolved_dir = str(watch_path.resolve())
        if resolved_dir != self._watched_dir:
            self.reset()
            self._watched_dir = resolved_dir

        current_candidates: dict[str, tuple[int, int]] = {}
        scanned = 0
        try:
            with os.scandir(resolved_dir) as entries:
                for entry in entries:
                    if scanned >= _MAX_FILES_PER_SCAN:
                        break
                    name = entry.name
                    if not name or name.startswith("."):
                        continue
                    low_name = name.lower()
                    if any(low_name.endswith(bad) for bad in _TEMP_SUFFIXES):
                        continue
                    ext = os.path.splitext(low_name)[1]
                    if ext not in MEDIA_EXTENSIONS:
                        continue
                    scanned += 1
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or stat.S_ISLNK(info.st_mode)
                        or (reparse_flag and (getattr(info, "st_file_attributes", 0) & reparse_flag))
                        or info.st_size <= 0
                    ):
                        continue
                    full_path = os.path.abspath(entry.path)
                    current_candidates[full_path] = (int(info.st_size), int(info.st_mtime_ns))
        except OSError:
            return 0

        # Prune pending entries for files that vanished.
        for stale in tuple(self._pending.keys() - current_candidates.keys()):
            self._pending.pop(stale, None)

        ready_paths: list[str] = []
        for path_str, sig in sorted(current_candidates.items()):
            norm_key = os.path.normcase(path_str)
            if norm_key in self._seen_paths:
                self._pending.pop(path_str, None)
                continue
            prev_sig = self._pending.get(path_str)
            if prev_sig is None or prev_sig != sig:
                # First observation or still changing on disk: wait for next poll.
                self._pending[path_str] = sig
                continue
            self._pending.pop(path_str, None)
            ready_paths.append(path_str)

        if not ready_paths:
            return 0

        # Deduplicate against existing media/job paths so restarting the app
        # never re-enqueues files already in the library.
        known_sources: set[str] = set()
        try:
            for media in controller.media.list_media():  # type: ignore[attr-defined]
                src = str(media.get("source_path") or "")
                if src:
                    known_sources.add(os.path.normcase(os.path.abspath(src)))
        except Exception:
            pass
        try:
            for job in controller.queue.list_jobs():  # type: ignore[attr-defined]
                src = str(job.get("source_path") or "")
                if src:
                    known_sources.add(os.path.normcase(os.path.abspath(src)))
        except Exception:
            pass

        to_import: list[str] = []
        for path_str in ready_paths:
            norm_key = os.path.normcase(path_str)
            self._seen_paths.add(norm_key)
            if norm_key not in known_sources:
                to_import.append(path_str)

        if not to_import:
            return 0

        try:
            imported_ids: list[str] = []
            for path_str in to_import:
                try:
                    results = controller.import_files([path_str])  # type: ignore[attr-defined]
                except Exception as exc:
                    log.warning("[watch] 跳过无法导入的媒体 %s: %s", os.path.basename(path_str), str(exc)[:120])
                    continue
                for res in results or ():
                    item = getattr(res, "item", None)
                    created_flag = getattr(res, "created", True)
                    if created_flag and isinstance(item, Mapping) and item.get("id"):
                        imported_ids.append(str(item["id"]))
            if not imported_ids:
                return 0
            queued = controller.enqueue_media(imported_ids)  # type: ignore[attr-defined]
            created = list(getattr(queued, "created", None) or ())
            if created and callable(on_enqueued):
                on_enqueued()
            if created:
                log.info("[watch] 自动导入并入队 %d 个媒体文件", len(created))
            return len(created)
        except Exception as exc:
            log.warning("[watch] 监听目录自动导入失败: %s: %s", type(exc).__name__, str(exc)[:160])
            return 0
