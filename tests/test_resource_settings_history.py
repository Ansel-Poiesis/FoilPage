# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Exercise real settings, restore transactions and bridge projections with isolated data."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime
import json
from threading import Event
from types import SimpleNamespace
import zipfile

import pytest

from backup_fixtures import refresh_backup_checksums
from app.bridge import Bridge
from app.controller import AppController
from app.maintenance import export_backup, import_backup
from engine.resource_settings import HISTORY_LIMIT, RESOURCE_FIELDS
from engine.settings import CURRENT_SETTINGS_VERSION, SettingsStore, SettingsValidationError


def _bridge(controller, api=None):
    return Bridge(controller, SimpleNamespace(running=False), controller.settings_store,
                  window_provider=lambda: None, on_quit=lambda: None, local_api_provider=lambda: api)


def test_baseline_ui_agent_and_no_credential_or_extension_exposure(tmp_path):
    store = SettingsStore(base_dir=tmp_path)
    with closing(AppController(store)) as controller:
        bridge = _bridge(controller)
        baseline = bridge.get_resource_status()["settings_history"]
        assert {e["field"] for e in baseline} == set(RESOURCE_FIELDS)
        assert all(e["source"] == "baseline" and e["before"] is None for e in baseline)
        bridge.save_settings({"idle_curb_minutes": 120, "agent_api_key": "fixture-secret"})
        bridge.save_settings({"idle_curb_minutes": 120})
        old = bridge.get_agent_settings()["revision"]
        assert bridge.save_agent_settings({"idle_curb_mode": "deep"}, old)["ok"]
        assert not bridge.save_agent_settings({"idle_curb_minutes": 0}, old)["ok"]
        controller.save_settings({"download_pending_timeout_minutes": 40})
        rows = bridge.get_resource_status()["settings_history"]
        assert [(e["field"], e["source"], e["before"], e["after"]) for e in rows[:3]] == [
            ("download_pending_timeout_minutes", "local", 120, 40),
            ("idle_curb_mode", "agent", "standard", "deep"),
            ("idle_curb_minutes", "ui", 15, 120),
        ]
        assert rows[3:] == baseline
        assert all(datetime.fromisoformat(e["at"]).tzinfo for e in rows)
        content = store.resource_history.path.read_text(encoding="utf-8")
        assert "fixture-secret" not in content and "agent_api_key" not in content
        assert "settings_history" not in store.load()
        assert "settings_history" not in bridge.agent_operations_facade()["get_resource_status"]()
        assert "settings_history" not in bridge.get_resource_status(False)
    with closing(AppController(store)) as controller:
        assert controller.settings["idle_curb_minutes"] == 120
        assert _bridge(controller).get_resource_status()["settings_history"] == rows


def test_watchdog_status_and_explicit_suspend_or_disable_take_precedence(tmp_path):
    with closing(AppController(SettingsStore(base_dir=tmp_path))) as controller:
        api = SimpleNamespace(running=True)
        bridge = _bridge(controller, api)
        assert bridge.get_resource_status(False)["local_api_status"] == "online"
        api.watchdog_status = "recovering"
        assert bridge.get_resource_status(False)["local_api_status"] == "recovering"
        bridge._resource_guard = SimpleNamespace(status=lambda: {"local_api_idle_suspended": True})
        assert bridge.get_resource_status(False)["local_api_status"] == "suspended"
        controller.settings["local_api_enabled"] = False
        assert bridge.get_resource_status(False)["local_api_status"] == "disabled"


def test_packaged_health_checks_startup_registration_without_modifying_it(tmp_path, monkeypatch):
    import sys
    from app import startup

    with closing(AppController(SettingsStore(base_dir=tmp_path))) as controller:
        bridge = _bridge(controller)
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        for registered in (True, False):
            monkeypatch.setattr(startup, "startup_enabled", lambda: registered)
            assert bridge.get_resource_status(False)["startup_registered"] is registered

        def denied():
            raise PermissionError

        monkeypatch.setattr(startup, "startup_enabled", denied)
        assert bridge.get_resource_status(False)["startup_registered"] is None


def test_saved_api_switch_tracks_the_listener_before_and_after_restart(tmp_path):
    store = SettingsStore(base_dir=tmp_path)
    with closing(AppController(store)) as controller:
        api = SimpleNamespace(running=True, watchdog_status="online")
        bridge = _bridge(controller, api)
        bridge.save_settings({"local_api_enabled": False})
        status = bridge.get_resource_status(False)
        assert status["local_api_running"] and status["local_api_status"] == "pending_disable"
        api.running = False
        assert bridge.get_resource_status(False)["local_api_status"] == "disabled"
    with closing(AppController(store)) as controller:
        bridge = _bridge(controller)
        assert bridge.get_resource_status(False)["local_api_status"] == "disabled"
        bridge.save_settings({"local_api_enabled": True})
        assert bridge.get_resource_status(False)["local_api_status"] == "pending_enable"
        bridge._resource_guard = SimpleNamespace(status=lambda: {"local_api_running": False})
        assert bridge.get_resource_status(False)["local_api_status"] == "starting"
        bridge._local_api_provider = lambda: SimpleNamespace(running=True, watchdog_status="online")
        assert bridge.get_resource_status(False)["local_api_status"] == "online"


def test_upgrade_cannot_overwrite_a_newer_edit_or_invent_an_external_rollback(tmp_path, monkeypatch):
    reader, writer = (SettingsStore(base_dir=tmp_path) for _ in range(2))
    reader.update(idle_curb_minutes=15)
    raw = json.loads(reader.path.read_text(encoding="utf-8"))
    raw["schema_version"] = CURRENT_SETTINGS_VERSION - 1
    reader.path.write_text(json.dumps(raw), encoding="utf-8")
    migrate = reader._migrate
    snapshot, resume = Event(), Event()

    def pause_after_read(data):
        if data["schema_version"] < CURRENT_SETTINGS_VERSION:
            snapshot.set()
            assert resume.wait(5)
        return migrate(data)

    monkeypatch.setattr(reader, "_migrate", pause_after_read)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(reader.load)
        try:
            assert snapshot.wait(5)
            writer.update(_source="ui", idle_curb_minutes=120)
        finally:
            resume.set()
        assert first.result(timeout=5)["idle_curb_minutes"] == 120
    assert writer.load()["idle_curb_minutes"] == 120
    edits = [row for row in writer.resource_history.entries() if row["source"] != "baseline"]
    assert [(r["source"], r["before"], r["after"]) for r in edits] == [("ui", 15, 120)]


def test_startup_library_binding_and_baseline_use_the_latest_settings(tmp_path, monkeypatch):
    from engine import library_location

    store, writer = (SettingsStore(base_dir=tmp_path) for _ in range(2))
    bind = library_location.bind_library_identity

    def bind_then_edit(*args):
        library_id = bind(*args)
        writer.update(_source="ui", idle_curb_minutes=120)
        return library_id

    monkeypatch.setattr(library_location, "bind_library_identity", bind_then_edit)
    with closing(AppController(store)) as controller:
        assert controller.settings["idle_curb_minutes"] == store.load()["idle_curb_minutes"] == 120
        assert store.resource_history.entries()[0]["source"] == "ui"


def test_upgrade_preserves_two_hour_idle_and_distinguishes_missing_from_external(tmp_path):
    store = SettingsStore(base_dir=tmp_path)
    store.update(idle_curb_minutes=120, download_pending_timeout_minutes=50)
    raw = json.loads(store.path.read_text(encoding="utf-8"))
    raw["schema_version"] = CURRENT_SETTINGS_VERSION - 1
    del raw["download_pending_timeout_minutes"]
    store.path.write_text(json.dumps(raw), encoding="utf-8")
    with closing(AppController(store)) as controller:
        assert controller.settings["idle_curb_minutes"] == 120
        row = store.resource_history.entries()[0]
        assert (row["source"], row["field"], row["before"], row["after"]) == (
            "migration", "download_pending_timeout_minutes", 50, 120)
    raw = json.loads(store.path.read_text(encoding="utf-8"))
    raw["idle_curb_minutes"] = 30
    store.path.write_text(json.dumps(raw), encoding="utf-8")
    with closing(AppController(store)):
        row = store.resource_history.entries()[0]
        assert (row["source"], row["before"], row["after"]) == ("external", 120, 30)


def test_restore_records_only_committed_local_changes(tmp_path, monkeypatch):
    source = SettingsStore(base_dir=tmp_path / "source")
    destination = SettingsStore(base_dir=tmp_path / "destination")
    archive = tmp_path / "fixture.zip"
    with closing(AppController(source)) as sender, closing(AppController(destination)) as target:
        sender.save_settings({"idle_curb_minutes": 120})
        target.save_settings({"idle_curb_minutes": 30})
        before = destination.resource_history.entries()
        assert export_backup(sender, source, str(archive))["ok"]
        with zipfile.ZipFile(archive) as zf:
            assert source.resource_history.path.name not in zf.namelist()
            assert "settings_history" not in json.loads(zf.read("settings.json"))
        save = destination.save

        def interrupt(settings):
            save(settings)
            raise OSError("synthetic failed restore")

        with monkeypatch.context() as patch:
            patch.setattr(destination, "save", interrupt)
            assert not import_backup(target, destination, str(archive))["ok"]
            assert destination.resource_history.entries() == before
        restored = import_backup(target, destination, str(archive))
        assert restored["ok"] and restored["restart_required"]
        first, *other = destination.resource_history.entries()
        assert other == before
        assert (first["source"], first["before"], first["after"]) == ("restore", 30, 120)
    with closing(AppController(destination)) as restored_controller:
        assert restored_controller.settings["idle_curb_minutes"] == 120
        assert destination.resource_history.entries() == [first, *other]


def test_startup_never_recovers_an_import_in_progress(tmp_path, monkeypatch):
    from app.backup_restore import RECOVERY_DIRECTORY, recover_interrupted_import
    from engine import settings

    importing, opening = (SettingsStore(base_dir=tmp_path) for _ in range(2))
    pending = tmp_path / RECOVERY_DIRECTORY
    attempted = Event()
    lock = settings.metadata_lock

    @contextmanager
    def track_lock(path):
        attempted.set()
        with lock(path):
            yield

    with ThreadPoolExecutor(1) as pool:
        with importing.write_transaction():
            pending.mkdir()
            monkeypatch.setattr(settings, "metadata_lock", track_lock)
            startup = pool.submit(recover_interrupted_import, opening)
            assert attempted.wait(3)
            assert pending.exists() and not startup.done()
            pending.rmdir()  # Normal import cleanup before releasing the lock.
        assert startup.result(timeout=5) is False


def test_restore_tracks_disk_changes_and_exports_the_committed_preferences(tmp_path):
    source = SettingsStore(base_dir=tmp_path / "source")
    destination = SettingsStore(base_dir=tmp_path / "destination")
    archive = tmp_path / "archive.zip"
    with closing(AppController(source)) as sender, closing(AppController(destination)) as target:
        sender.save_settings({"idle_curb_minutes": 120})
        target.save_settings({"idle_curb_minutes": 30})
        assert export_backup(sender, source, str(archive))["ok"]
        raw = json.loads(destination.path.read_text(encoding="utf-8"))
        raw["idle_curb_minutes"] = 60
        destination.path.write_text(json.dumps(raw), encoding="utf-8")
        result = import_backup(target, destination, str(archive))
        assert result["ok"]
        rows = destination.resource_history.entries()
        assert [(r["source"], r["before"], r["after"]) for r in rows[:2]] == [
            ("restore", 60, 120), ("external", 30, 60)]
        with zipfile.ZipFile(result["pre_backup"]) as zf:
            assert json.loads(zf.read("settings.json"))["idle_curb_minutes"] == 60
        exported = tmp_path / "reexport.zip"
        assert export_backup(target, destination, str(exported))["ok"]
        with zipfile.ZipFile(exported) as zf:
            assert json.loads(zf.read("settings.json"))["idle_curb_minutes"] == 120


def test_legacy_archive_without_resource_preferences_preserves_local_values(tmp_path):
    store = SettingsStore(base_dir=tmp_path / "profile")
    archive = tmp_path / "legacy.zip"
    with closing(AppController(store)) as controller:
        assert export_backup(controller, store, str(archive))["ok"]
        with zipfile.ZipFile(archive) as zf:
            members = {name: zf.read(name) for name in zf.namelist()}
        raw = json.loads(members["settings.json"])
        for key in RESOURCE_FIELDS:
            del raw[key]
        members["settings.json"] = json.dumps(raw).encode()
        refresh_backup_checksums(members)
        with zipfile.ZipFile(archive, "w") as zf:
            for name, data in members.items():
                zf.writestr(name, data)
        local = {"idle_curb_minutes": 120, "idle_curb_mode": "deep", "download_pending_timeout_minutes": 40}
        controller.save_settings(local)
        before = store.resource_history.entries()
        assert import_backup(controller, store, str(archive))["ok"]
        restored = store.load()
        assert {key: restored[key] for key in RESOURCE_FIELDS} == local
        assert store.resource_history.entries() == before


def test_history_bounded_atomic_and_rejects_unknown_data(tmp_path, monkeypatch):
    store = SettingsStore(base_dir=tmp_path)
    history = store.resource_history
    with pytest.raises(SettingsValidationError):
        store.update(idle_curb_minutes=-1)
    assert history.entries() == []
    history.observe(store.defaults())
    for i in range(HISTORY_LIMIT + 3):
        history.observe({"idle_curb_minutes": i})
    assert len(history.entries()) == HISTORY_LIMIT
    raw = json.loads(history.path.read_text(encoding="utf-8"))
    raw["entries"][2]["agent_api_key"] = "fixture-secret"
    raw["entries"][3]["after"] = "fixture-secret"
    raw["entries"][4]["field"] = "agent_api_key"
    history.path.write_text(json.dumps(raw), encoding="utf-8")
    filtered = json.dumps(history.entries())
    assert "fixture-secret" not in filtered and "agent_api_key" not in filtered
    with monkeypatch.context() as patch:
        def unavailable(*args):
            raise PermissionError("synthetic unavailable history")
        patch.setattr(history, "_write", unavailable)
        assert store.update(idle_curb_minutes=120)["idle_curb_minutes"] == 120
    with closing(AppController(store)):
        assert history.entries()[0]["source"] == "external"
        assert history.entries()[0]["after"] == 120
        assert "fixture-secret" not in history.path.read_text(encoding="utf-8")


def test_two_store_instances_preserve_other_fields_and_history_order(tmp_path):
    stores = [SettingsStore(base_dir=tmp_path) for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(stores[0].update, idle_curb_minutes=120),
                   pool.submit(stores[1].update, idle_curb_mode="deep")]
        for future in futures:
            future.result(timeout=5)
    state = stores[0].load()
    assert state["idle_curb_minutes"] == 120 and state["idle_curb_mode"] == "deep"
    rows = stores[1].resource_history.entries()
    assert len(rows) == 5
    assert {row["field"] for row in rows[:2]} == {"idle_curb_minutes", "idle_curb_mode"}
