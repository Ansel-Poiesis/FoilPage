# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Unit and integration tests for Recycle Bin deletion, storage slimming, and scheduled cleanup."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
import time
from unittest.mock import Mock
import uuid

import pytest

from app.agent_operations import AgentOperations, ApplicationOperationError
from app.bridge import Bridge
from app.controller import AppController
from engine.settings import SettingsStore
from engine.storage_slimmer import (
    StorageRetentionScheduler,
    storage_overview,
)
from engine.trash import remove_path, send_to_trash


@pytest.fixture
def env(tmp_path):
    store = SettingsStore(base_dir=tmp_path / "data")
    controller = AppController(store)
    bridge = Bridge(controller, Mock(), store, lambda: None, lambda: None)
    yield controller, bridge, store
    bridge.close_media_preview()
    controller.close()


def _make_managed_video(
    controller: AppController,
    name: str,
    *,
    content: bytes = b"x" * 2048,
    age_days: float = 0.0,
    transcribed: bool = False,
    doc_age_days: float | None = None,
    tags: list[str] | None = None,
    download_status: str = "done",
) -> dict:
    dl_dir = Path(controller.settings["download_dir"])
    dl_dir.mkdir(parents=True, exist_ok=True)
    path = dl_dir / name
    path.write_bytes(content)
    if age_days > 0:
        ts = time.time() - age_days * 86400.0
        os.utime(path, (ts, ts))
    item = controller.media.import_file(str(path)).item
    row = controller.downloads.create(
        f"https://www.bilibili.com/video/BV{uuid.uuid4().hex[:8]}",
        Path(name).stem,
        "bilibili",
        {},
    )
    controller.downloads.transition(row["id"], "resolving")
    controller.downloads.transition(row["id"], "downloading")
    controller.downloads.transition(row["id"], "imported", downloaded_path=str(path), media_id=item["id"])
    if download_status != "imported":
        controller.downloads.transition(row["id"], download_status)
    job_id = None
    final_path = None
    if transcribed:
        job_id = _make_job(
            controller,
            path,
            status="done",
            with_text=True,
            age_days=doc_age_days if doc_age_days is not None else age_days,
            tags=tags,
        )
        controller.downloads.transition(row["id"], download_status, job_id=job_id)
        final_path = Path(controller.queue.get_job(job_id)["final_path"])
    return {"path": path, "media": item, "download_id": row["id"], "job_id": job_id, "final_path": final_path}


def _make_job(
    controller: AppController,
    source: Path,
    *,
    status: str = "done",
    with_text: bool = True,
    age_days: float = 0.0,
    tags: list[str] | None = None,
) -> str:
    jid = uuid.uuid4().hex[:12]
    out_dir = Path(controller.settings["output_dir"])
    job_dir = out_dir / jid
    raw_path = None
    final_path = None
    if with_text:
        job_dir.mkdir(parents=True, exist_ok=True)
        raw_p = job_dir / "raw.md"
        final_p = job_dir / "final.md"
        raw_p.write_text("# Raw\n\nOriginal transcript text.\n", encoding="utf-8")
        final_p.write_text("# Final\n\nRefined document text.\n", encoding="utf-8")
        if age_days > 0:
            ts = time.time() - age_days * 86400.0
            for text_path in (raw_p, final_p):
                os.utime(text_path, (ts, ts))
        raw_path = str(raw_p)
        final_path = str(final_p)
    stamp = (datetime.now(timezone.utc) - timedelta(days=age_days)).isoformat(timespec="seconds")
    controller.queue.enqueue({
        "id": jid,
        "source_path": str(source),
        "output_dir": str(out_dir),
        "status": "queued",
        "whisper_model": "tiny",
        "device": "cpu",
        "language": "auto",
        "content_mode": "raw",
        "created_at": stamp,
        "updated_at": stamp,
        "raw_path": raw_path,
        "final_path": final_path,
        "error": "failed" if status == "failed" else None,
        "attempts": 1,
        "max_attempts": 3,
        "cancel_requested": False,
    })
    with sqlite3.connect(controller.queue.db_path) as conn:
        conn.execute("UPDATE jobs SET status=?, updated_at=?, created_at=? WHERE id=?", (status, stamp, stamp, jid))
    if tags:
        controller.queue.set_tags(jid, tags)
    return jid


def test_trash_remove_path_direct_symlink_and_win32_mock(tmp_path, monkeypatch):
    # The test fixture simulates successful recycling without touching the OS Recycle Bin.
    sample = tmp_path / "sample.mp4"
    sample.write_bytes(b"hello")
    assert remove_path(sample, use_recycle_bin=True) is True
    assert not sample.exists()
    assert remove_path(sample, use_recycle_bin=True) is False

    # Symlink removal must NEVER delete the link target.
    target = tmp_path / "real-target.mp4"
    target.write_bytes(b"precious")
    link = tmp_path / "link.mp4"
    try:
        link.symlink_to(target)
    except OSError:
        pass
    else:
        assert remove_path(link, use_recycle_bin=True) is True
        assert not link.exists()
        assert target.is_file() and target.read_bytes() == b"precious"

    # Exercise Win32 COM IFileOperation path with mock when allow_in_tests=True.
    from engine import trash as trash_mod

    victim = tmp_path / "recycle-me.txt"
    victim.write_text("bye", encoding="utf-8")
    recorded = {}

    def fake_ifileop(target_str: str) -> bool:
        recorded["target"] = target_str
        victim.unlink(missing_ok=True)
        return True

    if os.name == "nt":
        assert (trash_mod._RECYCLE_OPERATION_FLAGS & trash_mod._FOFX_RECYCLEONDELETE) != 0
        assert (trash_mod._RECYCLE_OPERATION_FLAGS & trash_mod._FOF_WANTNUKEWARNING) != 0
        assert trash_mod._drive_supports_recycle_bin(r"\\server\share\video.mp4") is False
        monkeypatch.setattr(trash_mod, "_recycle_via_ifileoperation", fake_ifileop)
        assert send_to_trash(victim, allow_in_tests=True) is True
        assert not recorded["target"].startswith("\\\\?\\")
        assert not victim.exists()


def test_storage_overview_and_safe_slim_preserves_webview_profile(env, tmp_path):
    controller, bridge, store = env
    base = Path(store.base_dir)

    # Managed downloads (1 transcribed, 1 untranscribed) + 1 external import
    _make_managed_video(controller, "done-video.mp4", content=b"a" * 4096, transcribed=True)
    _make_managed_video(controller, "raw-video.mp4", content=b"b" * 2048, transcribed=False)
    ext_dir = tmp_path / "external"
    ext_dir.mkdir()
    ext_file = ext_dir / "user-import.mp4"
    ext_file.write_bytes(b"e" * 3072)
    controller.media.import_file(str(ext_file))

    # Missing video index record
    gone = Path(controller.settings["download_dir"]) / "already-gone.mp4"
    gone.write_bytes(b"z" * 512)
    controller.media.import_file(str(gone))
    gone.unlink()

    # Failed task, cancelled task, and empty-shell done job
    _make_job(controller, ext_file, status="failed", with_text=False)
    _make_job(controller, ext_file, status="cancelled", with_text=False)
    _make_job(controller, ext_file, status="done", with_text=False)

    # Caches: video-compat, video-covers, WebView2 regenerable cache vs Cookies/Local Storage
    compat_dir = base / "cache" / "video-compat"
    compat_dir.mkdir(parents=True, exist_ok=True)
    (compat_dir / ("a" * 64 + ".mp4")).write_bytes(b"c" * 5000)

    covers_dir = base / "cache" / "video-covers"
    covers_dir.mkdir(parents=True, exist_ok=True)
    (covers_dir / ("b" * 64 + ".jpg")).write_bytes(b"j" * 1500)

    wv_default = base / "cache" / "webview2" / "EBWebView" / "Default"
    (wv_default / "Cache").mkdir(parents=True, exist_ok=True)
    (wv_default / "Cache" / "data_0").write_bytes(b"w" * 8000)
    (wv_default / "Code Cache").mkdir(parents=True, exist_ok=True)
    (wv_default / "Code Cache" / "bundle.bin").write_bytes(b"k" * 4000)
    (wv_default / "Local Storage").mkdir(parents=True, exist_ok=True)
    cookies_file = wv_default / "Cookies"
    cookies_file.write_bytes(b"precious-cookies" * 100)
    ls_file = wv_default / "Local Storage" / "0001.ldb"
    ls_file.write_bytes(b"precious-storage" * 100)

    overview = bridge.get_storage_overview()
    assert overview["ok"] is True
    assert overview["downloads"]["managed_count"] == 2
    assert overview["downloads"]["managed_bytes"] == 6144
    assert overview["downloads"]["transcribed_count"] == 1
    assert overview["downloads"]["transcribed_bytes"] == 4096
    assert overview["video_compat"]["bytes"] == 5000
    assert overview["video_covers"]["bytes"] == 1500
    assert overview["webview_cache"]["bytes"] == 12000  # Cookies/Local Storage excluded!
    assert overview["missing_videos_count"] == 1
    assert overview["failed_tasks_count"] == 2
    assert overview["empty_shell_jobs_count"] == 1

    # Default one-click slim cleans caches, missing video records, and vacuums DB
    res = bridge.slim_storage({
        "clean_temp_and_logs": True,
        "clean_video_compat": True,
        "clean_video_covers": True,
        "clean_webview_cache": True,
        "vacuum_database": True,
        "clean_missing_videos": True,
    })
    assert res["ok"] is True
    assert res["breakdown"]["video_compat"] == 5000
    assert res["breakdown"]["video_covers"] == 1500
    assert res["breakdown"]["webview_cache"] == 12000
    assert res["removed_missing_videos"] == 1
    assert cookies_file.is_file() and ls_file.is_file()
    assert ext_file.is_file()

    # Targeted cleanup of failed tasks & empty shells
    res2 = bridge.slim_storage({"clean_failed_tasks": True, "clean_empty_shells": True})
    assert res2["ok"] is True
    assert res2["removed_failed_tasks"] == 2
    assert res2["removed_empty_shells"] == 1
    after = storage_overview(controller)
    assert after["failed_tasks_count"] == 0
    assert after["empty_shell_jobs_count"] == 0
    assert after["missing_videos_count"] == 0


def test_record_cleanup_keeps_unregistered_sources_and_private_notes(env):
    controller, bridge, _ = env
    source = Path(controller.settings["download_dir"]) / "local-import.mp4"
    source.write_bytes(b"unregistered source")
    controller.media.import_file(str(source))
    _make_job(controller, source, status="failed", with_text=False)
    active = _make_job(controller, source, status="running", with_text=False)
    empty = _make_job(controller, source, status="done", with_text=False)
    notes = Path(controller.settings["output_dir"]) / empty / "private.md"
    notes.parent.mkdir(parents=True)
    notes.write_bytes(b"notes")
    res = bridge.slim_storage({"clean_failed_tasks": True, "clean_empty_shells": True})
    assert res["removed_failed_tasks"] == res["removed_empty_shells"] == 1
    assert controller.queue.get_job(active)["status"] == "running"
    assert source.read_bytes() == b"unregistered source"
    assert notes.read_bytes() == b"notes"


def test_recycle_rejection_preserves_file_and_all_registrations(env, monkeypatch):
    controller, bridge, _ = env
    managed = _make_managed_video(controller, "rejected.mp4", transcribed=True)
    media_id, jid = managed["media"]["id"], managed["job_id"]
    job = controller.queue.get_job(jid)
    download = controller.downloads.get(managed["download_id"])
    before = {p: p.read_bytes() for p in (managed["path"], Path(job["raw_path"]), managed["final_path"])}
    # Fail the second operation after another file already entered the simulated bin.
    from engine import trash

    original = trash.send_to_trash
    attempts = []

    def reject_after_first(path, **kwargs):
        attempts.append(path)
        return len(attempts) == 1 and original(path, **kwargs)

    monkeypatch.setattr(trash, "send_to_trash", reject_after_first)
    assert not bridge.delete_library_items(["job:" + jid], True)["ok"]
    assert len(attempts) > 1
    assert not bridge.delete_texts(["job:" + jid])["ok"]
    result = bridge.batch_delete_videos([media_id])
    assert result["removed"] == 0 and result["skipped"] == 1
    assert "回收站" in result["error"]
    assert not bridge.delete_task_videos(["job:" + jid])["removed"]
    assert not bridge.delete_tasks(["job:" + jid])["ok"]
    assert not bridge.delete_tasks(["dl:" + download["id"]])["ok"]
    assert controller.queue.get_job(jid) == job
    assert controller.downloads.get(download["id"]) == download
    assert controller.media.get_media(media_id)["id"] == media_id
    assert all(path.read_bytes() == data for path, data in before.items())
    assert not list(managed["final_path"].parent.glob(".text-delete-*"))
    controller.settings["delete_to_recycle_bin"] = False
    assert bridge.delete_library_items(["job:" + jid], True)["ok"]
    assert not any(path.exists() for path in before)


def test_retention_uses_latest_edit_and_rechecks_before_removing(env, monkeypatch):
    controller, bridge, _ = env
    old = _make_managed_video(controller, "edited.mp4", transcribed=True, doc_age_days=45)
    jid = old["job_id"]
    settings = {**controller.settings, "auto_clean_documents_days": 30}
    scheduler = controller.storage_retention
    assert scheduler.preview(controller, settings)["documents"]["count"] == 1
    revision = controller.read_document_text(jid)["revision"]
    assert bridge.update_reader_text("job:" + jid, "final", "fresh edit", revision)["ok"]
    assert scheduler.preview(controller, settings)["documents"]["count"] == 0
    assert scheduler.run_if_due(controller, settings, force=True)["removed_documents"] == 0
    assert old["final_path"].read_text() == "fresh edit"
    ts = time.time() - 45 * 86400
    os.utime(old["final_path"], (ts, ts))
    delete_texts = controller.delete_texts

    def edit_before_commit(ids, **kwargs):
        old["final_path"].write_text("external edit")
        return delete_texts(ids, **kwargs)

    monkeypatch.setattr(controller, "delete_texts", edit_before_commit)
    assert scheduler.run_if_due(controller, settings, force=True)["removed_documents"] == 0
    assert old["final_path"].read_text() == "external edit"


@pytest.mark.parametrize("recycle", (True, False))
def test_batch_video_bytes_exclude_skipped_files_and_recycle_bin(env, recycle):
    controller, bridge, _ = env
    controller.settings["delete_to_recycle_bin"] = recycle
    first = _make_managed_video(controller, "first.mp4", content=b"f" * 2048)
    busy = _make_managed_video(controller, "busy.mp4", content=b"b" * 4096)
    _make_job(controller, busy["path"], status="running", with_text=False)
    res = bridge.batch_delete_videos([first["media"]["id"], busy["media"]["id"]])
    assert res["ok"] and res["removed"] == 1 and res["skipped"] == 1
    assert res["recycled"] == int(recycle)
    assert res["freed_bytes"] == (0 if recycle else 2048)
    assert busy["path"].is_file()


def test_list_cleanup_candidates_filters_and_protects_external_and_active(env, tmp_path):
    controller, bridge, _ = env
    old_done = _make_managed_video(
        controller, "old-done.mp4", content=b"1" * 10000, age_days=15, transcribed=True, tags=["ai"],
    )
    fresh_raw = _make_managed_video(
        controller, "fresh-raw.mp4", content=b"2" * 4000, age_days=1, transcribed=False,
    )
    # Active running job on a managed download must be excluded
    active = _make_managed_video(controller, "active.mp4", content=b"3" * 20000, age_days=20)
    _make_job(controller, active["path"], status="running", with_text=False)

    # External import must NEVER appear in managed video candidates
    ext = tmp_path / "external-clip.mp4"
    ext.write_bytes(b"e" * 50000)
    controller.media.import_file(str(ext))

    all_v = bridge.list_cleanup_candidates("videos", "all", "size_desc")
    assert all_v["ok"] is True
    ids = [i["id"] for i in all_v["items"]]
    assert ids == [old_done["media"]["id"], fresh_raw["media"]["id"]]

    only_done = bridge.list_cleanup_candidates("videos", "transcribed", "oldest")
    assert [i["id"] for i in only_done["items"]] == [old_done["media"]["id"]]

    older_7 = bridge.list_cleanup_candidates("videos", "older_7d", "oldest")
    assert [i["id"] for i in older_7["items"]] == [old_done["media"]["id"]]

    # Documents cleanup listing
    docs = bridge.list_cleanup_candidates("documents", "with_video", "size_desc", "ai")
    assert docs["ok"] is True
    assert len(docs["items"]) == 1
    assert docs["items"][0]["task_id"] == f"job:{old_done['job_id']}"
    assert docs["items"][0]["has_video"] is True
    assert docs["items"][0]["video_size_bytes"] == 10000


def test_workbench_acts_only_on_confirmed_rows_and_counts_merged_failures_once(env, tmp_path):
    controller, bridge, _ = env
    original = tmp_path / "original.mp4"
    original.write_bytes(b"input")
    done, hidden = [_make_job(controller, original, status="done", with_text=True) for _ in range(2)]
    failed, other = [_make_job(controller, original, status="failed", with_text=False) for _ in range(2)]
    linked, standalone = [controller.downloads.create(
        f"https://www.bilibili.com/video/BV{uuid.uuid4().hex[:8]}", "sample", "bilibili", {}
    )["id"] for _ in range(2)]
    for task_id in (linked, standalone):
        controller.downloads.transition(task_id, "resolving")
    controller.downloads.transition(linked, "failed", job_id=failed)
    controller.downloads.transition(standalone, "failed")
    assert bridge.clear_completed([])["removed"] == 0
    assert bridge.clean_failed_tasks([])["removed"] == 0
    assert bridge.clear_completed(["job:" + done, "job:" + failed])["removed"] == 1
    assert controller.queue.get_job(done)["archived"]
    assert not controller.queue.get_job(hidden)["archived"]
    result = bridge.clean_failed_tasks(["job:" + failed, "job:" + hidden])
    assert result["removed_visible"] == 1 and result["removed"] == 2
    assert controller.downloads.get(linked) is None and controller.queue.get_job(failed) is None
    assert controller.queue.get_job(other) and controller.queue.get_job(hidden)
    assert controller.downloads.get(standalone)
    assert bridge.clean_failed_tasks(["dl:" + standalone])["removed_visible"] == 1
    assert controller.queue.get_job(other) and original.is_file()


def test_delete_task_videos_only_and_clean_helpers(env, tmp_path):
    controller, bridge, _ = env
    managed = _make_managed_video(controller, "managed.mp4", content=b"m" * 4096, transcribed=True)

    # External import transcribed job: video must NEVER be deleted
    ext = tmp_path / "external.mp4"
    ext.write_bytes(b"e" * 4096)
    controller.media.import_file(str(ext))
    ext_jid = _make_job(controller, ext, status="done", with_text=True)

    res = bridge.delete_task_videos([f"job:{managed['job_id']}", f"job:{ext_jid}"])
    assert res["ok"] is True
    assert res["removed"] == [f"job:{managed['job_id']}"]
    assert res["skipped"] == 1
    assert not managed["path"].exists()
    assert managed["final_path"].is_file()  # Text document preserved!
    assert controller.queue.get_job(managed["job_id"]) is not None  # Task record preserved!
    assert ext.is_file()  # External video untouched!

    # Failed/cancelled & empty shell helpers via bridge
    _make_job(controller, ext, status="failed", with_text=False)
    _make_job(controller, ext, status="done", with_text=False)
    r_failed = bridge.clean_failed_tasks()
    assert r_failed["ok"] is True and r_failed["removed"] == 1
    r_shells = bridge.clean_empty_shell_jobs()
    assert r_shells["ok"] is True and r_shells["removed"] == 1


def test_scheduled_retention_preview_interval_and_rules(env, tmp_path):
    controller, _bridge, store = env
    base = Path(store.base_dir)
    scheduler = StorageRetentionScheduler(base)

    old_done = _make_managed_video(
        controller, "old-done.mp4", content=b"1" * 5000, age_days=14, transcribed=True, doc_age_days=45,
    )
    old_untrans = _make_managed_video(
        controller, "old-untrans.mp4", content=b"2" * 6000, age_days=20, transcribed=False,
    )
    fresh_done = _make_managed_video(
        controller, "fresh-done.mp4", content=b"3" * 4000, age_days=2, transcribed=True, doc_age_days=2,
    )
    ext = tmp_path / "user-keep.mp4"
    ext.write_bytes(b"u" * 9000)
    controller.media.import_file(str(ext))

    # Old vs fresh video-compat cache
    compat = base / "cache" / "video-compat"
    compat.mkdir(parents=True, exist_ok=True)
    old_cache = compat / ("c" * 64 + ".mp4")
    old_cache.write_bytes(b"o" * 3000)
    old_ts = time.time() - 10 * 86400.0
    os.utime(old_cache, (old_ts, old_ts))
    fresh_cache = compat / ("d" * 64 + ".mp4")
    fresh_cache.write_bytes(b"f" * 1000)

    # Disabled by default -> no-op
    res_off = scheduler.run_if_due(controller, controller.settings, force=True)
    assert res_off["enabled"] is False and res_off["ran"] is False

    # Configure transcribed_only + 7 days videos + 5 days cache, documents_days=0 (off)
    policy_settings = {
        **controller.settings,
        "auto_clean_videos_days": 7,
        "auto_clean_videos_scope": "transcribed_only",
        "auto_clean_cache_days": 5,
        "auto_clean_documents_days": 0,
        "auto_cleanup_interval_hours": 24,
    }
    now = time.time()
    prev = scheduler.preview(controller, policy_settings, now=now)
    assert prev["enabled"] is True
    assert prev["videos"]["count"] == 1
    assert prev["cache"]["count"] == 1
    assert prev["documents"]["count"] == 0

    run1 = scheduler.run_if_due(controller, policy_settings, now=now)
    assert run1["ran"] is True
    assert run1["removed_videos"] == 1
    assert run1["removed_cache_files"] == 1
    assert run1["removed_documents"] == 0
    assert not old_done["path"].exists()
    assert old_done["final_path"].is_file()  # Document kept because documents_days=0!
    assert old_untrans["path"].is_file()  # Untranscribed protected by transcribed_only!
    assert fresh_done["path"].is_file()
    assert not old_cache.exists() and fresh_cache.is_file()
    assert ext.is_file()

    # Interval gating: running again 1 hour later skips
    run2 = scheduler.run_if_due(controller, policy_settings, now=now + 3600)
    assert run2["ran"] is False

    # Opt-in old document cleanup + downloads_max_gib eviction
    opt_in_settings = {
        **policy_settings,
        "auto_clean_videos_days": 0,
        "auto_clean_videos_scope": "all_managed",
        "auto_clean_downloads_max_gib": 0.000005,  # ~5.3 KB cap -> forces oldest eviction
        "auto_clean_documents_days": 30,
    }
    run3 = scheduler.run_if_due(controller, opt_in_settings, now=now + 25 * 3600)
    assert run3["ran"] is True
    assert run3["removed_videos"] == 1  # old_untrans evicted first (oldest)
    assert not old_untrans["path"].exists()
    assert fresh_done["path"].is_file()
    assert run3["removed_documents"] == 1  # old_done doc (45d) cleaned, fresh_done doc (2d) kept
    assert not old_done["final_path"].exists()
    assert fresh_done["final_path"].is_file()


def test_agent_operations_storage_and_settings_confirmation_guards(env):
    _controller, bridge, _ = env
    ops = AgentOperations({
        "get_storage_overview": bridge.get_storage_overview,
        "slim_storage": bridge.slim_storage,
        "get_auto_cleanup_preview": bridge.get_auto_cleanup_preview,
        "run_auto_cleanup_now": bridge.run_auto_cleanup_now,
        "save_settings": bridge.save_settings,
    })
    assert ops.call("maintenance.storage_overview", {})["ok"] is True
    assert ops.call("maintenance.auto_cleanup_preview", {})["ok"] is True

    # Destructive maintenance ops require confirm=True
    with pytest.raises(ApplicationOperationError) as err:
        ops.call("maintenance.slim_storage", {}, confirm=False)
    assert err.value.code == "confirmation_required"
    assert ops.call("maintenance.slim_storage", {"options": {"clean_missing_videos": True}}, confirm=True)["ok"] is True

    with pytest.raises(ApplicationOperationError) as err2:
        ops.call("maintenance.run_auto_cleanup", {}, confirm=False)
    assert err2.value.code == "confirmation_required"

    # Auto-cleanup & disabling recycle bin settings require confirm=True
    rev = "a" * 64
    for patch in (
        {"auto_clean_videos_days": 14},
        {"auto_clean_documents_days": 30},
        {"auto_clean_orphans_enabled": True},
        {"delete_to_recycle_bin": False},
    ):
        with pytest.raises(ApplicationOperationError) as guard_err:
            ops.validate("settings.update", {"changes": patch, "expected_revision": rev}, confirm=False)
        assert guard_err.value.code == "confirmation_required"
        ops.validate("settings.update", {"changes": patch, "expected_revision": rev}, confirm=True)


def test_recycle_bin_drive_eligibility_and_predelete_abort(monkeypatch):
    if os.name != "nt":
        pytest.skip("Windows Recycle Bin semantics only")
    from engine import trash as trash_mod

    assert trash_mod._drive_supports_recycle_bin(r"\\server\share\file.mp4") is False
    assert trash_mod._drive_supports_recycle_bin(r"\\?\UNC\server\share\file.mp4") is False
    assert trash_mod._drive_supports_recycle_bin("relative/path.mp4") is False
    # Non-fixed drive (e.g. removable/remote) must be rejected before IFileOperation.
    with monkeypatch.context() as mp:
        class _FakeKernel:
            @staticmethod
            def GetDriveTypeW(_root: str) -> int:
                return 2  # DRIVE_REMOVABLE

        mp.setattr(trash_mod, "_KERNEL32", _FakeKernel())
        assert trash_mod._drive_supports_recycle_bin(r"E:\clip.mp4") is False

    # MTA thread detection triggers STA worker thread fallback instead of failing silently.
    sta_calls: list[str] = []
    with monkeypatch.context() as mp:
        def _fake_sta(target: str) -> tuple[bool, bool]:
            sta_calls.append(target)
            if len(sta_calls) == 1:
                return False, True  # First call simulates RPC_E_CHANGED_MODE (MTA caller)
            return True, False

        mp.setattr(trash_mod, "_recycle_via_ifileoperation_sta", _fake_sta)
        assert trash_mod._recycle_via_ifileoperation(r"C:\fake\clip.mp4") is True
        assert len(sta_calls) == 2


def test_cleanup_safety_guards_busy_doc_offline_output_audio_and_exfat_fallback(env, tmp_path, monkeypatch):
    import threading
    from engine.storage_slimmer import list_cleanup_candidates, slim_storage

    controller, bridge, store = env
    base = Path(store.base_dir)

    # 1) Managed audio file must appear in list_cleanup_candidates(kind="videos")
    audio_item = _make_managed_video(controller, "podcast.m4a", content=b"a" * 4096, age_days=15, transcribed=True)
    candidates = list_cleanup_candidates(controller, kind="videos", filter_mode="all")
    assert any(item["id"] == audio_item["media"]["id"] for item in candidates["items"])

    # 2) Active recent video-compat .tmp and locked _compat_locks must be preserved by slim_storage
    compat_dir = base / "cache" / "video-compat"
    compat_dir.mkdir(parents=True, exist_ok=True)
    active_tmp = compat_dir / "active-transcode.tmp"
    active_tmp.write_bytes(b"in-progress")
    old_tmp = compat_dir / "stale-transcode.tmp"
    old_tmp.write_bytes(b"stale")
    old_ts = time.time() - 3600.0
    os.utime(old_tmp, (old_ts, old_ts))

    active_lock = threading.Lock()
    active_lock.acquire()
    idle_lock = threading.Lock()
    fake_preview = Mock()
    fake_preview._compat_locks = {"busy": active_lock, "idle": idle_lock}
    fake_preview._compat_locks_guard = threading.Lock()
    try:
        slim_res = slim_storage(controller, {"clean_video_compat": True}, preview_server=fake_preview)
        assert slim_res["ok"] is True
        assert active_tmp.is_file()
        assert not old_tmp.exists()
        assert "busy" in fake_preview._compat_locks
        assert "idle" not in fake_preview._compat_locks
    finally:
        active_lock.release()

    # 3) run_if_due skips documents reported busy by bridge.is_document_busy_for_deletion
    busy_doc = _make_managed_video(controller, "busy.mp4", content=b"b" * 2048, age_days=45, transcribed=True)
    scheduler = StorageRetentionScheduler(base)
    policy = {
        **controller.settings,
        "auto_clean_documents_days": 30,
        "auto_cleanup_interval_hours": 1,
    }
    bridge._verify = {"running": True, "task_id": busy_doc["job_id"]}
    try:
        res_busy = scheduler.run_if_due(
            controller,
            policy,
            force=True,
            busy_document_check=bridge.is_document_busy_for_deletion,
        )
    finally:
        bridge._verify = {"running": False, "task_id": ""}
    assert res_busy["ran"] is True
    assert res_busy["removed_documents"] == 0
    assert busy_doc["final_path"].is_file()

    # 4) Concurrent run_auto_cleanup_now + background storage_retention.run_if_due never deadlocks
    errors: list[Exception] = []

    def _bg_sweep() -> None:
        try:
            for _ in range(5):
                controller.storage_retention.run_if_due(
                    controller,
                    policy,
                    force=True,
                    busy_document_check=bridge.is_document_busy_for_deletion,
                )
        except Exception as exc:
            errors.append(exc)

    def _manual_sweep() -> None:
        try:
            for _ in range(5):
                bridge.run_auto_cleanup_now()
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=_bg_sweep)
    t2 = threading.Thread(target=_manual_sweep)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert not t1.is_alive() and not t2.is_alive(), "Deadlock detected between background and manual auto-cleanup"
    assert not errors

    # 5) clean_empty_shell_jobs must refuse to purge when output_dir is offline/missing
    missing_out = tmp_path / "offline-drive-output"
    controller.settings["output_dir"] = str(missing_out)
    assert controller.clean_empty_shell_jobs() == 0

    # 6) _stage_library_removal falls back to copy2 when hardlink_to raises OSError (exFAT)
    exfat_dir = tmp_path / "exfat-job"
    exfat_dir.mkdir(parents=True, exist_ok=True)
    sample_file = exfat_dir / "exfat-sample.md"
    sample_file.write_text("# Keep\n", encoding="utf-8")
    monkeypatch.setattr(Path, "hardlink_to", Mock(side_effect=OSError("not supported on exFAT")))
    with pytest.raises(RuntimeError, match="rollback"):
        with controller._stage_library_removal("job-exfat", exfat_dir, {sample_file}):
            raise RuntimeError("rollback")
    assert sample_file.is_file() and sample_file.read_text(encoding="utf-8") == "# Keep\n"
    with controller._stage_library_removal("job-exfat", exfat_dir, {sample_file}):
        pass
    assert not sample_file.exists()


def test_failed_cleanup_rechecks_status_after_acquiring_writer(env, tmp_path):
    controller, _, _ = env
    jid = _make_job(controller, tmp_path / "test.mp4", status="failed")
    completed = []

    def finish_retry(sql):
        # A worker commits after confirmation but immediately before SQLite
        # takes the cleanup writer lock. Callback exceptions are swallowed.
        if sql == "BEGIN IMMEDIATE" and not completed:
            with sqlite3.connect(controller.queue.db_path, timeout=0.1) as worker:
                worker.execute("UPDATE jobs SET status='done' WHERE id=?", (jid,))
            worker.close()
            completed.append(jid)

    db = controller.queue._conn
    db.set_trace_callback(finish_retry)
    try:
        result = controller.clean_failed_and_cancelled_tasks({"job:" + jid})
    finally:
        db.set_trace_callback(None)
    assert completed == [jid]
    assert result["removed"] == 0
    assert controller.queue.get_job(jid)["status"] == "done"


def test_failed_cleanup_rolls_back_linked_download_and_preserves_receipt(env, tmp_path):
    controller, _, _ = env
    source = tmp_path / "source.mp4"
    source.write_bytes(b"original")
    jid = _make_job(controller, source, status="failed")
    final = Path(controller.queue.get_job(jid)["final_path"])
    store = controller.downloads
    request_id = uuid.uuid4().hex
    did = store.create(
        "https://example.com/video", "test", "generic", {"client_request_id": request_id},
    )["id"]
    store.transition(did, "resolving")
    store.transition(did, "failed", job_id=jid)
    db = controller.queue._conn
    with db:
        db.execute(
            "INSERT INTO manifests(job_id,source_path,backend,model,language,duration_sec,"
            "raw_path,final_path,content_mode,prompt_version,created_at) "
            "SELECT id,source_path,'local',whisper_model,language,1,raw_path,final_path,"
            "content_mode,'v1',created_at FROM jobs WHERE id=?", (jid,),
        )
        db.execute(
            "CREATE TRIGGER stop_download_delete BEFORE DELETE ON download_jobs "
            "BEGIN SELECT RAISE(ABORT, 'synthetic cleanup failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="synthetic cleanup failure"):
        controller.clean_failed_and_cancelled_tasks({"job:" + jid})
    assert not db.in_transaction
    assert controller.queue.get_job(jid) and store.get(did)
    assert db.execute("SELECT 1 FROM manifests WHERE job_id=?", (jid,)).fetchone()
    assert not store.client_request_cancelled(request_id)
    db.execute("DROP TRIGGER stop_download_delete")
    result = controller.clean_failed_and_cancelled_tasks({"job:" + jid})
    assert result["removed"] == 2 and result["removed_visible"] == 1
    assert store.client_request_cancelled(request_id)
    assert not db.execute("SELECT 1 FROM manifests WHERE job_id=?", (jid,)).fetchone()
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert source.read_bytes() == b"original" and final.is_file()
