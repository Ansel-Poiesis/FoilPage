# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Tests for zero-thread stability-gated auto-watch folder ingestion."""
from __future__ import annotations

from app.controller import AppController
from app.folder_watcher import FolderWatcher
from engine.settings import SettingsStore


def test_folder_watcher_requires_two_stable_polls_and_deduplicates(tmp_path):
    store = SettingsStore(base_dir=tmp_path / "data")
    controller = AppController(store)
    try:
        watch_dir = tmp_path / "watch"
        watch_dir.mkdir()
        settings = {**controller.settings, "auto_watch_enabled": False, "auto_watch_dir": str(watch_dir)}
        watcher = FolderWatcher(poll_interval_seconds=10.0)
        enqueued_calls: list[int] = []

        media = watch_dir / "lecture.mp3"
        media.write_bytes(b"ID3" + b"\x00" * 512)
        (watch_dir / "notes.txt").write_text("ignore", encoding="utf-8")
        (watch_dir / "recording.mp4.part").write_bytes(b"partial")

        # Disabled -> no-op.
        assert watcher.poll_if_due(controller, settings, on_enqueued=lambda: enqueued_calls.append(1), now=100.0) == 0

        # Enabled -> first poll observes file as pending (does not ingest immediately).
        settings["auto_watch_enabled"] = True
        assert watcher.poll_if_due(controller, settings, on_enqueued=lambda: enqueued_calls.append(1), now=100.0) == 0
        assert len(controller.queue.list_jobs()) == 0

        # Poll too soon (< interval) -> throttled.
        assert watcher.poll_if_due(controller, settings, on_enqueued=lambda: enqueued_calls.append(1), now=105.0) == 0

        # File still growing -> stays pending, not ingested prematurely.
        media.write_bytes(b"ID3" + b"\x00" * 1024)
        assert watcher.poll_if_due(controller, settings, on_enqueued=lambda: enqueued_calls.append(1), now=115.0) == 0
        assert len(controller.queue.list_jobs()) == 0

        # Next poll with unchanged size & mtime -> stable, imported and enqueued!
        count = watcher.poll_if_due(controller, settings, on_enqueued=lambda: enqueued_calls.append(1), now=130.0)
        assert count == 1
        assert len(enqueued_calls) == 1
        jobs = controller.queue.list_jobs()
        assert len(jobs) == 1
        assert jobs[0]["source_path"].endswith("lecture.mp3")

        # Subsequent poll or fresh watcher restart never re-enqueues the same file.
        assert watcher.poll_if_due(controller, settings, now=150.0) == 0
        fresh_watcher = FolderWatcher(poll_interval_seconds=10.0)
        assert fresh_watcher.poll_if_due(controller, settings, now=200.0) == 0
        assert fresh_watcher.poll_if_due(controller, settings, now=215.0) == 0
        assert len(controller.queue.list_jobs()) == 1
    finally:
        controller.close()
