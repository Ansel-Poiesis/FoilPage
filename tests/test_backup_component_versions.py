# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Reject unknown component formats before publishing an imported backup."""
from __future__ import annotations

import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path
from unittest import mock

import pytest

from app.controller import AppController
from app.maintenance import export_backup, import_backup
from engine.download_store import SCHEMA_VERSION as DOWNLOAD_SCHEMA_VERSION
from engine.download_store import DownloadReceiptError
from engine.media_store import SCHEMA_VERSION as MEDIA_SCHEMA_VERSION
from engine.settings import SettingsStore
from backup_fixtures import refresh_backup_checksums


@pytest.mark.parametrize("component", ["media", "downloads"])
def test_future_component_backup_import_rejected_without_touching_live_data(tmp_path, component):
    controller = AppController(SettingsStore(base_dir=tmp_path / "data"))
    try:
        output = Path(controller.settings["output_dir"]) / "personal.md"
        output.write_text("keep current content", encoding="utf-8")
        archive = tmp_path / "current.zip"
        assert export_backup(controller, controller.settings_store, str(archive))["ok"]
        with zipfile.ZipFile(archive) as incoming:
            contents = {name: incoming.read(name) for name in incoming.namelist()}
        database = tmp_path / "future.db"
        database.write_bytes(contents["library.db"])
        with sqlite3.connect(database) as connection:
            connection.execute("UPDATE app_schema SET version=99 WHERE component=?", (component,))
        connection.close()
        contents["library.db"] = database.read_bytes()
        contents["output/personal.md"] = b"future backup content"
        refresh_backup_checksums(contents)
        future = tmp_path / "future.zip"
        with zipfile.ZipFile(future, "w") as target:
            for name, content in contents.items():
                target.writestr(name, content)
        old_settings = dict(controller.settings)
        with mock.patch("app.maintenance.apply_backup_import") as apply:
            result = import_backup(controller, controller.settings_store, str(future))
        assert not result["ok"]
        assert component in result["error"] and "99" in result["error"]
        apply.assert_not_called()
        assert output.read_text(encoding="utf-8") == "keep current content"
        assert controller.settings == old_settings
        assert controller.queue.list_jobs() == []
        assert controller.media.list_media() == []
        assert controller.downloads._conn.execute(
            "SELECT version FROM app_schema WHERE component=?", (component,)
        ).fetchone()[0] == {"media": MEDIA_SCHEMA_VERSION, "downloads": DOWNLOAD_SCHEMA_VERSION}[component]
    finally:
        controller.close()


def test_restored_version_two_receipts_migrate_when_reopened(tmp_path):
    settings = SettingsStore(base_dir=tmp_path / "data")
    with closing(AppController(settings)) as controller:
        current = tmp_path / "original.zip"
        assert export_backup(controller, settings, str(current))["ok"]
        with zipfile.ZipFile(current) as archive:
            contents = {name: archive.read(name) for name in archive.namelist()}
        legacy = tmp_path / "version-two.db"
        legacy.write_bytes(contents["library.db"])
        with closing(sqlite3.connect(legacy)) as db, db:
            db.execute("DROP TRIGGER tombstone_deleted_download")
            db.execute("DROP TABLE download_request_variants")
            db.execute("UPDATE app_schema SET version=2 WHERE component='downloads'")
            db.execute("INSERT INTO download_requests VALUES ('old-receipt', 'old-task')")
            db.execute("INSERT INTO download_request_intents VALUES ('old-receipt', 0)")
        contents["library.db"] = legacy.read_bytes()
        refresh_backup_checksums(contents)
        archive_path = tmp_path / "version-two.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            for name, data in contents.items():
                archive.writestr(name, data)
        restored = import_backup(controller, settings, str(archive_path))
        assert restored["ok"], restored
        assert controller.downloads.client_request_cancelled("old-receipt")
        with pytest.raises(DownloadReceiptError) as immediate:
            controller.downloads.create("https://example.com/old", "", "generic", {"client_request_id": "old-receipt"})
        assert immediate.value.code == "cancelled"
    with closing(AppController(settings)) as reopened:
        assert reopened.downloads.client_request_cancelled("old-receipt")
        with pytest.raises(DownloadReceiptError) as replay:
            reopened.downloads.create("https://example.com/old", "", "generic", {"client_request_id": "old-receipt"})
        assert replay.value.code == "cancelled"
        assert reopened.downloads.list() == []


def test_restored_audio_alias_keeps_its_own_receipt_after_backup_and_delete(tmp_path):
    settings = SettingsStore(base_dir=tmp_path / "data")
    with closing(AppController(settings)) as controller:
        store = controller.downloads
        row = store.create("https://youtu.be/qualtest001", "", "youtube", {"quality": "720p"})
        store.promote_transcription(row["id"], request_id="audio-alias-0001", variant="audio-only")
        store.request_cancel(row["id"])
        archive = tmp_path / "alias.zip"
        assert export_backup(controller, settings, str(archive))["ok"]
        store.delete(row["id"])
        assert import_backup(controller, settings, str(archive))["ok"]
        store = controller.downloads
        restored = store.find_by_client_request_id("audio-alias-0001")
        assert restored["id"] == row["id"]
        assert store.accepted_variant("audio-alias-0001", restored) == "audio-only"
        store.delete(row["id"])
        assert not store._conn.execute("SELECT * FROM download_request_variants").fetchall()
