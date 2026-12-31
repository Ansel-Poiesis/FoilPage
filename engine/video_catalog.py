# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Bounded, incremental discovery of explicitly selected local video folders.

Listing requests never wait for traversal, full-file hashing or media probes.
Discovery registers media only: no jobs, providers, file moves or deletion.
"""
from __future__ import annotations

import os
import stat
import threading
import time
from pathlib import Path
from typing import Mapping

from .media_store import MediaImportCancelled, VIDEO_EXTS, MediaStoreError, is_video_file


def _ordinary(path: Path) -> bool:
    try:
        info = path.lstat()
        return not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400
    except OSError:
        return False


def scan_roots(settings: Mapping) -> tuple[Path, ...]:
    values = [settings.get("download_dir", ""), *settings.get("video_scan_directories", [])]
    roots: list[Path] = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            continue
        path = Path(value).expanduser().absolute()
        if not path.is_absolute() or not _ordinary(path):
            continue
        # Reject symlink/junction parents rather than discovering files outside
        # the user's explicitly chosen tree through a reparse alias.
        if any(not _ordinary(parent) for parent in path.parents):
            continue
        path = path.resolve()
        if not path.is_dir() or path in roots:
            continue
        roots.append(path)
    return tuple(roots)


class VideoCatalog:
    def __init__(self, media_store, *, clock=time.monotonic, wall_clock=time.time,
                 min_interval: float = 30.0, max_files: int = 20000, max_depth: int = 12):
        self.media = media_store
        self.clock, self.wall_clock = clock, wall_clock
        self.min_interval, self.max_files, self.max_depth = min_interval, max_files, max_depth
        self._lock = threading.RLock()
        self._closed = threading.Event()
        self._scan_cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_request = float("-inf")
        self._configuration = None
        self._seen: dict[str, tuple[int, int, str]] = {}
        self._checked_webm = False
        self._state = {"state": "idle", "running": False, "visited": 0, "created": 0,
                       "unchanged": 0, "skipped": 0, "errors": 0, "roots_count": 0,
                       "revision": 0, "started_at": None, "finished_at": None, "limited": False,
                       "changed": False}

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._state)

    def request_scan(self, settings: Mapping, *, force: bool = False, exclude_paths=()) -> dict:
        # Resolve paths in the worker too; avoid network-mounted directories
        # making a UI-facing request wait for filesystem availability.
        values = (str(settings.get("download_dir", "")), tuple(settings.get("video_scan_directories", [])),
                  settings.get("video_scan_recursive", False) is True)
        excluded = {os.path.normcase(os.path.abspath(str(p))) for p in exclude_paths if p}
        with self._lock:
            if self._closed.is_set() or self._state["running"]:
                return dict(self._state)
            if not force and values == self._configuration and self.clock() - self._last_request < self.min_interval:
                return dict(self._state)
            self._last_request, self._configuration = self.clock(), values
            self._scan_cancel = threading.Event()
            self._state.update(state="scanning", running=True, visited=0, created=0, unchanged=0,
                               skipped=0, errors=0, roots_count=0, started_at=self.wall_clock(),
                               finished_at=None, limited=False, changed=False)
            self._state["revision"] += 1
            frozen = {"download_dir": values[0], "video_scan_directories": values[1], "video_scan_recursive": values[2]}
            self._thread = threading.Thread(target=self._scan,
                                            args=(frozen, excluded, self._scan_cancel), daemon=True,
                                            name="shengjian-video-catalog")
            self._thread.start()
            return dict(self._state)

    def cancel_scan(self) -> dict:
        """Stop the current discovery pass without removing its partial imports."""
        with self._lock:
            if self._state["running"] and not self._closed.is_set():
                self._scan_cancel.set()
                self._state["state"] = "cancelling"
                self._state["revision"] += 1
            return dict(self._state)

    def _tick(self, **changes):
        with self._lock:
            for key, value in changes.items():
                self._state[key] += value
            self._state["revision"] += 1

    def _scan(self, settings, excluded, cancel_event):
        visited: set[str] = set()
        confirmed_present: set[str] = set()
        changed = False
        pending_deltas = {"visited": 0, "created": 0, "unchanged": 0, "skipped": 0, "errors": 0}
        pending_total = 0
        last_flush = self.clock()

        def flush(*, force: bool = False) -> None:
            nonlocal pending_total, last_flush
            if not pending_total:
                return
            now = self.clock()
            if not force and pending_total < 32 and (now - last_flush) < 0.1:
                return
            with self._lock:
                for key, delta in pending_deltas.items():
                    if delta:
                        self._state[key] += delta
                        pending_deltas[key] = 0
                self._state["revision"] += 1
            pending_total = 0
            last_flush = now

        def bump(**changes: int) -> None:
            nonlocal pending_total
            for key, delta in changes.items():
                pending_deltas[key] += delta
                pending_total += delta
            if pending_total >= 32 or (self.clock() - last_flush) >= 0.1:
                flush(force=True)

        try:
            roots = scan_roots(settings)
            with self._lock:
                self._state["roots_count"] = len(roots)
            list_scan_index = getattr(self.media, "list_scan_index", None)
            indexed = list_scan_index() if callable(list_scan_index) else {}
            recursive = bool(settings["video_scan_recursive"])
            for root in roots:
                pending = [(root, 0)]
                while pending and not cancel_event.is_set():
                    folder, depth = pending.pop()
                    try:
                        with os.scandir(folder) as entries:
                            for entry in entries:
                                if cancel_event.is_set():
                                    break
                                try:
                                    info = entry.stat(follow_symlinks=False)
                                except OSError:
                                    bump(skipped=1)
                                    continue
                                if stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & 0x400):
                                    bump(skipped=1)
                                    continue
                                if stat.S_ISDIR(info.st_mode):
                                    if recursive and depth < self.max_depth:
                                        pending.append((Path(entry.path), depth + 1))
                                    continue
                                if not stat.S_ISREG(info.st_mode):
                                    continue
                                if os.path.splitext(entry.name)[1].lower() not in VIDEO_EXTS:
                                    continue
                                key = os.path.normcase(os.path.abspath(entry.path))
                                if key in visited:
                                    continue
                                visited.add(key)
                                bump(visited=1)
                                if len(visited) > self.max_files:
                                    flush(force=True)
                                    with self._lock:
                                        self._state["limited"] = True
                                    pending.clear()
                                    break
                                if key in excluded or entry.name.startswith(".") or info.st_size <= 0 or self.wall_clock() - info.st_mtime < 2:
                                    bump(skipped=1)
                                    continue
                                db_entry = indexed.get(key)
                                if (
                                    db_entry is not None
                                    and db_entry[1] == info.st_size
                                    and db_entry[2] == info.st_mtime_ns
                                    and not db_entry[3]
                                ):
                                    self._seen[key] = (info.st_size, info.st_mtime_ns, db_entry[0])
                                    confirmed_present.add(key)
                                    bump(unchanged=1)
                                    continue
                                if not indexed:
                                    old = self._seen.get(key)
                                    if old and old[:2] == (info.st_size, info.st_mtime_ns):
                                        cached = None
                                        try:
                                            cached = self.media.get_media(old[2])
                                        except MediaStoreError:
                                            pass
                                        if cached is not None and not cached["missing"]:
                                            confirmed_present.add(key)
                                            bump(unchanged=1)
                                            continue
                                if not is_video_file(Path(entry.path)):
                                    bump(skipped=1)
                                    continue
                                flush(force=True)
                                try:
                                    result = self.media.import_file(
                                        entry.path,
                                        fast_if_unchanged=True,
                                        cancel_event=cancel_event,
                                    )
                                except MediaImportCancelled:
                                    break
                                except (OSError, MediaStoreError, ValueError):
                                    bump(errors=1)
                                    continue
                                confirmed_present.add(key)
                                if result.created or (db_entry is not None and (db_entry[3] or db_entry[1] != info.st_size or db_entry[2] != info.st_mtime_ns)):
                                    changed = True
                                self._seen[key] = (info.st_size, info.st_mtime_ns, result.item["id"])
                                bump(**{"created" if result.created else "unchanged": 1})
                    except OSError:
                        bump(errors=1)
                if len(visited) > self.max_files or cancel_event.is_set():
                    break
            flush(force=True)
            if not self._checked_webm and hasattr(self.media, "correct_webm_types"):
                if self.media.correct_webm_types(cancel_event):
                    changed = True
                self._checked_webm = not cancel_event.is_set()
            # Keep records even when files disappear. Availability is metadata,
            # not authority to remove tasks, documents or original media.
            if not cancel_event.is_set():
                try:
                    self.media.refresh_missing(cancel_event=cancel_event, present_paths=confirmed_present)
                except TypeError:
                    self.media.refresh_missing(cancel_event=cancel_event)
                if getattr(self.media, "last_refresh_changed", 0):
                    changed = True
            with self._lock:
                state = "cancelled" if cancel_event.is_set() else "done"
                if state == "done" and not self._state["limited"]:
                    # Prune entries no longer present on disk after a full scan.
                    self._seen = {key: value for key, value in self._seen.items() if key in visited}
                self._state.update(state=state, running=False, finished_at=self.wall_clock(), changed=changed)
                self._state["revision"] += 1
        except Exception:
            flush(force=True)
            with self._lock:
                state = "cancelled" if cancel_event.is_set() else "error"
                self._state.update(state=state, running=False, finished_at=self.wall_clock(), changed=changed)
                if state == "error":
                    self._state["errors"] += 1
                self._state["revision"] += 1

    def close(self, *, timeout: float = 5.0) -> bool:
        with self._lock:
            self._closed.set()
            self._scan_cancel.set()
            thread = self._thread
        if thread is not None:
            thread.join(timeout=max(0.0, timeout))
        return thread is None or not thread.is_alive()
