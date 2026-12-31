# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Runtime resource efficiency, lease epoch, cancellation, and desktop lifecycle tests."""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from app import desktop_web, media_preview, native_notifications, process_manager, run_engine, worker
from app.media_preview import MediaPreviewServer
from app.task_notifications import TaskNotifications
from engine import audio, queue_store
from engine.contracts import EngineError
from engine.settings import SettingsStore


# ------------------------------------------------ 1. Desktop bug fixes & themes
def test_resource_busy_probe_uses_video_catalog_snapshot_and_fallbacks():
    def _make_app(video_catalog):
        app = desktop_web.WebDesktopApp.__new__(desktop_web.WebDesktopApp)
        app.controller = SimpleNamespace(
            has_pending_transcription=lambda: False,
            has_active_downloads=lambda: False,
            video_catalog=video_catalog,
        )
        app.bridge = SimpleNamespace(
            _has_active_postprocessing=lambda: False,
            _model_download={},
        )
        app.local_api = None
        return app

    # Real VideoCatalog exposes snapshot() (not status()).
    app_snapshot = _make_app(SimpleNamespace(snapshot=lambda: {"running": True, "state": "scanning"}))
    busy, reasons = app_snapshot._resource_busy_probe()
    assert busy is True
    assert "video_scan" in reasons

    # When both snapshot() and status() exist, snapshot() wins.
    app_both = _make_app(
        SimpleNamespace(
            snapshot=lambda: {"running": True},
            status=lambda: {"running": False},
        )
    )
    busy, reasons = app_both._resource_busy_probe()
    assert busy is True
    assert "video_scan" in reasons

    # Legacy test stub exposing only status() still works.
    app_legacy = _make_app(SimpleNamespace(status=lambda: {"running": True}))
    busy, reasons = app_legacy._resource_busy_probe()
    assert busy is True
    assert "video_scan" in reasons

    # Idle scan is not marked busy.
    app_idle = _make_app(SimpleNamespace(snapshot=lambda: {"running": False}))
    busy, reasons = app_idle._resource_busy_probe()
    assert busy is False
    assert reasons == []


@pytest.mark.parametrize(
    "theme_name,expected_native,expected_dark",
    [
        ("paper", "light", False),
        ("light", "light", False),
        ("latte", "light", False),
        ("nord-light", "light", False),
        ("LATTE", "light", False),
        ("Nord-Light", "light", False),
        ("dark", "dark", True),
        ("gruvbox", "dark", True),
        ("rose-pine", "dark", True),
        ("", "dark", True),
    ],
)
def test_set_native_theme_maps_light_palettes_including_latte_and_nord_light(
    theme_name: str, expected_native: str, expected_dark: bool, monkeypatch: pytest.MonkeyPatch
):
    app = desktop_web.WebDesktopApp.__new__(desktop_web.WebDesktopApp)
    app._window = None
    app._native_theme = "dark"
    dwm_calls: list[tuple[int, bool]] = []
    monkeypatch.setattr(app, "_native_hwnd", lambda: 4242)
    monkeypatch.setattr(
        desktop_web,
        "_set_dwm_window_colors",
        lambda hwnd, *, dark: dwm_calls.append((hwnd, dark)),
    )

    app.set_native_theme(theme_name)
    assert app._native_theme == expected_native
    assert dwm_calls == [(4242, expected_dark)]


# ------------------------------------ 2. Notification loop & push thread efficiency
def test_notification_poll_interval_adapts_to_activity_visibility_and_curb():
    fn = desktop_web._notification_poll_interval
    assert fn(has_active_tasks=True, window_hidden=True, is_curbed=True, idle_ticks=5) == 1.0
    assert fn(has_active_tasks=False, window_hidden=False, is_curbed=False, idle_ticks=0) == 1.0
    assert fn(has_active_tasks=False, window_hidden=False, is_curbed=False, idle_ticks=1) == 1.0
    assert fn(has_active_tasks=False, window_hidden=False, is_curbed=False, idle_ticks=2) == 3.0
    assert fn(has_active_tasks=False, window_hidden=True, is_curbed=False, idle_ticks=0) == 10.0
    assert fn(has_active_tasks=False, window_hidden=False, is_curbed=True, idle_ticks=0) == 10.0


def test_notification_loop_releases_close_lock_before_slow_retention_and_skips_same_snapshot():
    app = desktop_web.WebDesktopApp.__new__(desktop_web.WebDesktopApp)
    app._closed = False
    app._close_lock = threading.RLock()
    app._window = None
    app._window_hidden = False
    app._push_timer = None
    app._push_wake = threading.Event()
    app._push_thread = None
    app._notification_stop = threading.Event()
    app._notification_thread = None
    app._notification_events = []
    app._notification_events_lock = threading.Lock()
    app._quit_watchdog_armed = True
    app.worker = mock.Mock()
    app.tray = None
    app.local_api = None

    cached_rows = [{"task_id": "job:1", "status": "done", "updated_at": "1"}]
    update_calls = 0
    expiry_calls = 0
    in_retention = threading.Event()
    release_retention = threading.Event()

    def _update(tasks, enabled=True):
        nonlocal update_calls
        update_calls += 1
        return []

    def _slow_retention(*_args, **_kwargs):
        in_retention.set()
        release_retention.wait(5.0)

    def _expiry():
        nonlocal expiry_calls
        expiry_calls += 1

    app._notifications = SimpleNamespace(update=_update)
    app.bridge = SimpleNamespace(
        get_notification_tasks=lambda: cached_rows,
        sync_subscription_in_background=lambda: None,
        sync_product_notifications_in_background=lambda: None,
        close_postprocessing=lambda: None,
        close_media_preview=lambda: None,
    )
    app.controller = SimpleNamespace(
        settings={"task_notifications": True},
        media_action_lock=threading.RLock(),
        failed_task_retention=SimpleNamespace(run_if_due=lambda _s: None),
        storage_retention=SimpleNamespace(run_if_due=_slow_retention),
        close=mock.Mock(),
    )
    app._plan_expiry_notice_once = _expiry
    guard_wake = threading.Event()
    tick_count = 0

    def _tick():
        nonlocal tick_count
        tick_count += 1
        return "noop"

    app.resource_guard = SimpleNamespace(is_curbed=False, wake_event=guard_wake, tick=_tick)

    loop = threading.Thread(target=app._notification_loop, daemon=True)
    app._notification_thread = loop
    loop.start()
    guard_wake.set()
    assert in_retention.wait(2.0), "retention should run on first tick"

    # Second tick with identical cached_rows must skip duplicate update scan and throttle expiry check.
    release_retention.set()
    time.sleep(0.05)
    release_retention.clear()
    in_retention.clear()
    guard_wake.set()
    assert in_retention.wait(2.0), "second tick should enter retention"
    assert update_calls == 1, "identical cached snapshot object should skip duplicate traversal"
    assert expiry_calls == 1, "expiry check should be throttled to 300s interval"

    # While retention is blocked, _close_lock must NOT be held!
    acquired = app._close_lock.acquire(blocking=False)
    assert acquired is True, "_close_lock must be released before slow retention runs"
    app._close_lock.release()

    t0 = time.monotonic()
    close_done = threading.Event()

    def _do_close():
        app._close()
        close_done.set()

    closer = threading.Thread(target=_do_close, daemon=True)
    closer.start()
    time.sleep(0.05)
    release_retention.set()
    assert close_done.wait(2.0), "_close() should complete promptly when retention is outside _close_lock"
    assert time.monotonic() - t0 < 2.0
    loop.join(2.0)
    assert not loop.is_alive()
    assert app._closed is True


def test_single_push_thread_sleeps_while_hidden_and_wakes_immediately_on_show():
    app = desktop_web.WebDesktopApp.__new__(desktop_web.WebDesktopApp)
    app._closed = False
    app._close_lock = threading.RLock()
    app._window = mock.Mock()
    app._window_hidden = True
    app._launch_context = {"mode": "background", "sequence": 0}
    app._push_timer = None
    app._push_wake = threading.Event()
    app._push_thread = None
    app._notification_stop = threading.Event()
    app._notification_thread = None
    app._notification_events = []
    app._notification_events_lock = threading.Lock()
    app._quit_watchdog_armed = True
    app.worker = mock.Mock()
    app.tray = None
    app.local_api = None
    app.controller = SimpleNamespace(settings={"setup_completed": True}, close=mock.Mock())

    pushed = threading.Event()
    push_count = 0

    def _push_state(_events=None):
        nonlocal push_count
        push_count += 1
        pushed.set()

    app.bridge = SimpleNamespace(
        push_state=_push_state,
        close_postprocessing=lambda: None,
        close_media_preview=lambda: None,
    )

    try:
        app._start_push_timer(initial_delay=0.0)
        first_thread = app._push_thread
        assert first_thread is not None and first_thread.is_alive()
        # Calling _start_push_timer again reuses the same single thread.
        app._start_push_timer(initial_delay=0.0)
        assert app._push_thread is first_thread
        # While hidden in tray, no state push should occur.
        time.sleep(0.1)
        assert push_count == 0
        assert app._push_timer is None

        # Showing the window wakes the single persistent push thread immediately.
        app._show_from_api()
        assert pushed.wait(1.0), "_show_from_api should wake push thread immediately"
        assert push_count >= 1
    finally:
        app._close()
    assert first_thread is not None
    first_thread.join(timeout=2.0)
    assert not first_thread.is_alive()


# ----------------------------------------- 3. TaskNotifications key pruning
def test_task_notifications_prunes_deleted_task_keys():
    notify = mock.Mock(return_value=True)
    monitor = TaskNotifications(notify)
    initial = [
        {"task_id": f"job:{i}", "status": "done", "kind": "transcription", "updated_at": "1", "display_title": f"t{i}"}
        for i in range(50)
    ]
    assert monitor.update(initial) == []
    assert len(monitor._states) == 50

    # After 45 tasks are deleted/purged, _states must shrink to only live keys.
    remaining = initial[:5]
    assert monitor.update(remaining) == []
    assert set(monitor._states.keys()) == {f"job:{i}" for i in range(5)}

    # Live tasks remain deduplicated; a newly completed live task notifies once.
    new_done = {"task_id": "job:new", "status": "done", "kind": "transcription", "updated_at": "2", "display_title": "新"}
    events = monitor.update([*remaining, new_done])
    assert len(events) == 1
    assert events[0]["task_id"] == "job:new"
    assert set(monitor._states.keys()) == {*(f"job:{i}" for i in range(5)), "job:new"}


# ----------------------------------- 4. extract_audio cooperative cancellation
def test_extract_audio_cooperative_cancel_terminates_popen_and_removes_partial_wav(tmp_path, monkeypatch):
    video = tmp_path / "long.mp4"
    video.write_bytes(b"fake-video")
    wav = tmp_path / "out.wav"
    wav.write_bytes(b"partial-wav")

    cancel_flag = {"cancelled": False}
    terminated: list[str] = []

    class FakePopen:
        def __init__(self, cmd, **_kwargs):
            self.cmd = cmd
            self._rc: int | None = None
            self.is_probe = "-f" in cmd and "null" in cmd

        def poll(self):
            return self._rc

        def wait(self, timeout=None):
            if self.is_probe:
                self._rc = 0
                return 0
            if self._rc is not None:
                return self._rc
            cancel_flag["cancelled"] = True
            raise subprocess.TimeoutExpired(self.cmd, timeout or 0.2)

        def terminate(self):
            terminated.append("terminate")
            self._rc = -15

        def kill(self):
            terminated.append("kill")
            self._rc = -9

    monkeypatch.setattr(audio, "get_ffmpeg", lambda _p="": "fake-ffmpeg")
    monkeypatch.setattr(audio.subprocess, "Popen", FakePopen)

    with pytest.raises(EngineError) as exc_info:
        audio.extract_audio(str(video), str(wav), cancel_check=lambda: cancel_flag["cancelled"])
    assert exc_info.value.code == "cancelled"
    assert terminated == ["terminate"]
    assert not wav.exists(), "partial WAV must be cleaned up on cancellation"


def test_run_engine_forwards_cancel_check_to_extract_audio(tmp_path, monkeypatch):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video-bytes")
    out_dir = tmp_path / "out"
    seen_cancel = {}

    def fake_extract(video_path, audio_path, ffmpeg="", cancel_check=None):
        seen_cancel["cb"] = cancel_check
        raise EngineError("cancelled", "作业已取消")

    monkeypatch.setattr(run_engine.dll, "add_runtime_dll_dirs", lambda: None)
    monkeypatch.setattr(run_engine.audio, "extract_audio", fake_extract)

    sentinel = lambda: False  # noqa: E731
    with pytest.raises(EngineError) as exc:
        run_engine.run(str(video), str(out_dir), "tiny", "cpu", "zh", "", "job123", cancel_check=sentinel)
    assert exc.value.code == "cancelled"
    assert seen_cancel["cb"] is sentinel


# ---------------------------- 5. MediaPreview atomic write, throttled prune & stop
def test_media_preview_atomic_cover_write_throttled_prune_and_fingerprint_cleanup(tmp_path, monkeypatch):
    cache_dir = tmp_path / "covers"
    server = MediaPreviewServer(SimpleNamespace(), cache_dir)
    monkeypatch.setattr(
        media_preview,
        "extract_frame_data_urls",
        lambda *a, **k: [{"data_url": "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8JPEG").decode()}],
    )

    replace_calls: list[tuple[Path, Path]] = []
    real_replace = os.replace

    def tracking_replace(src, dst):
        replace_calls.append((Path(src), Path(dst)))
        return real_replace(src, dst)

    monkeypatch.setattr(media_preview.os, "replace", tracking_replace)

    glob_calls = 0
    orig_glob = Path.glob

    def counting_glob(self_path, pattern):
        nonlocal glob_calls
        if self_path == cache_dir and pattern == "*.jpg":
            glob_calls += 1
        return orig_glob(self_path, pattern)

    monkeypatch.setattr(Path, "glob", counting_glob)

    # First-screen 20 covers: atomic temp+os.replace for every cover, but only 1 directory scan!
    for i in range(20):
        src = tmp_path / f"v{i}.mp4"
        src.write_bytes(f"video-{i}".encode())
        cover_path = server.cover({"id": f"{i:012x}", "duration_sec": 10.0}, src)
        assert cover_path is not None and cover_path.read_bytes() == b"\xff\xd8JPEG"
    assert len(replace_calls) == 20
    assert all(src.suffix == ".tmp" and dst.suffix == ".jpg" for src, dst in replace_calls)
    assert list(cache_dir.glob("*.tmp")) == []
    assert glob_calls == 1, f"expected 1 throttled scan for 20 covers (95% reduction), got {glob_calls}"

    # Writing 32 more covers triggers the count-based prune threshold.
    for i in range(20, 52):
        src = tmp_path / f"v{i}.mp4"
        src.write_bytes(f"video-{i}".encode())
        server.cover({"id": f"{i:012x}", "duration_sec": 10.0}, src)
    assert glob_calls == 2

    # Evicting oldest covers (>300) also cleans _media_fingerprints and _covers.
    monkeypatch.setattr(media_preview, "_COVER_MAX_FILES", 5)
    evicted = server._prune_covers(force=True)
    assert evicted == 47
    remaining_stems = {p.stem for p in orig_glob(cache_dir, "*.jpg")}
    assert len(remaining_stems) == 5
    for fps in server._media_fingerprints.values():
        assert fps.issubset(remaining_stems)
    assert len(server._media_fingerprints) <= 5


def test_media_preview_compat_ffmpeg_stops_immediately_and_cleans_tmp(tmp_path, monkeypatch):
    server = MediaPreviewServer(SimpleNamespace(), tmp_path / "covers")
    source = tmp_path / "hevc.mp4"
    source.write_bytes(b"hevc")
    tmp_out = tmp_path / "out.tmp"
    tmp_out.write_bytes(b"partial")

    started = threading.Event()
    terminated = threading.Event()

    class HangingPopen:
        def __init__(self, cmd, **_kwargs):
            self.cmd = cmd
            self._rc: int | None = None
            started.set()

        def wait(self, timeout=None):
            if self._rc is not None:
                return self._rc
            time.sleep(min(timeout or 0.1, 0.05))
            raise subprocess.TimeoutExpired(self.cmd, timeout or 0.1)

        def terminate(self):
            self._rc = -15
            terminated.set()

        def kill(self):
            self._rc = -9
            terminated.set()

    monkeypatch.setattr(media_preview.subprocess, "Popen", HangingPopen)

    result_box: list[bool] = []
    t = threading.Thread(
        target=lambda: result_box.append(server._run_compat_ffmpeg("ffmpeg", source, tmp_out, use_nvenc=False)),
        daemon=True,
    )
    t.start()
    assert started.wait(2.0)
    server.stop()
    t.join(timeout=2.0)
    assert not t.is_alive()
    assert result_box == [False]
    assert terminated.is_set()
    assert not tmp_out.exists(), "compat .tmp file must be removed on stop"


# ------------------------------------ 6. Persistent toast worker idle auto-exit
def test_persistent_toast_worker_reuses_burst_and_exits_after_idle(monkeypatch):
    spawned: list[object] = []

    class FakeToastProc:
        def __init__(self, *_args, **_kwargs):
            self.written: list[str] = []
            self._exited = False
            self._replies = ["READY", "OK", "OK", "OK"]
            self.stdin = self
            self.stdout = self
            self.closed = False
            spawned.append(self)

        def write(self, text: str):
            self.written.append(text)
            if "__EXIT__" in text:
                self._exited = True

        def flush(self):
            pass

        def close(self):
            self.closed = True
            self._exited = True

        def readline(self) -> str:
            if self._replies:
                return self._replies.pop(0) + "\n"
            return ""

        def poll(self):
            return 0 if self._exited else None

        def wait(self, timeout=None):
            self._exited = True
            return 0

        def kill(self):
            self._exited = True

    monkeypatch.setattr(native_notifications.subprocess, "Popen", FakeToastProc)
    toast_worker = native_notifications._PersistentToastWorker(idle_timeout_sec=0.15)
    try:
        assert toast_worker.send("payload-1") is True
        assert toast_worker.send("payload-2") is True
        # Burst toasts reuse the exact same PowerShell process.
        assert len(spawned) == 1
        assert toast_worker._proc is spawned[0]

        # After idle silence, the PowerShell process exits automatically to free RAM.
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and toast_worker._proc is not None:
            time.sleep(0.02)
        assert toast_worker._proc is None
        assert any("__EXIT__" in line for line in spawned[0].written)

        # A subsequent toast transparently starts a new process.
        assert toast_worker.send("payload-3") is True
        assert len(spawned) == 2
    finally:
        toast_worker.shutdown()


# --------------- 7. Worker settings cache, idle model unload, slots & lease epoch
def test_worker_account_ready_caches_settings_stat_until_file_changes(tmp_path, monkeypatch):
    settings_store = SettingsStore(base_dir=tmp_path)
    settings_store.save(settings_store.load())
    store = queue_store.QueueStore(str(tmp_path / "queue.db"))
    try:
        w = worker.Worker(store, settings_store=settings_store)
        loads_count = 0
        real_load = settings_store.load

        def counting_load():
            nonlocal loads_count
            loads_count += 1
            return real_load()

        monkeypatch.setattr(settings_store, "load", counting_load)
        assert w._account_ready() is True
        assert w._account_ready() is True
        assert w._account_ready() is True
        assert loads_count == 1, "unchanged settings.json should not be re-parsed on every poll"
        assert w._settings_stat_cache is not None and len(w._settings_stat_cache) == 3

        # Writing corrupted JSON invalidates cache and pauses claiming (failures are never cached).
        settings_store.path.write_text("{broken-json", encoding="utf-8")
        assert w._account_ready() is False
        assert w._settings_stat_cache is None
        assert loads_count == 2

        # Syntactically valid JSON with illegal schema/field must ALSO be rejected by full load().
        settings_store.path.write_text(
            json.dumps({"schema_version": 999, "theme": "dark"}),
            encoding="utf-8",
        )
        assert w._account_ready() is False
        assert w._settings_stat_cache is None
        assert loads_count == 3

        # Illegal field value in valid schema version must also be rejected.
        bad_field = settings_store.defaults()
        bad_field["idle_curb_minutes"] = -5
        settings_store.path.write_text(json.dumps(bad_field), encoding="utf-8")
        assert w._account_ready() is False
        assert w._settings_stat_cache is None
        assert loads_count == 4

        # Restoring valid settings resumes claiming and caches stat.
        settings_store.save(settings_store.defaults())
        assert w._account_ready() is True
        assert loads_count == 5
        assert w._account_ready() is True
        assert loads_count == 5

        # Transient OSError during load() pauses claiming without poisoning cache.
        w._settings_stat_cache = None
        fail_once = {"fail": True}

        def flaky_load():
            nonlocal loads_count
            loads_count += 1
            if fail_once["fail"]:
                fail_once["fail"] = False
                raise PermissionError("transient AV lock")
            return real_load()

        monkeypatch.setattr(settings_store, "load", flaky_load)
        assert w._account_ready() is False
        assert w._settings_stat_cache is None
        assert w._account_ready() is True
        assert w._settings_stat_cache is not None
    finally:
        store.close()


def test_worker_idle_unloads_cached_model_and_calls_ctranslate2_unload(tmp_path, monkeypatch):
    run_engine.clear_model_cache()
    unload_calls: list[dict] = []

    class FakeCTranslate2Inner:
        def unload_model(self, *, to_cpu: bool = False):
            unload_calls.append({"to_cpu": to_cpu})

    class FakeWhisperModel:
        def __init__(self):
            self.model = FakeCTranslate2Inner()

    monkeypatch.setattr(
        run_engine.asr,
        "load_whisper_model",
        lambda *_a, **_k: (FakeWhisperModel(), "cuda"),
    )
    run_engine._load_model_cached("tiny", "cuda", "")
    assert run_engine.has_loaded_model() is True

    fake_now = [1000.0]
    trim_calls: list[int] = []
    monkeypatch.setattr("app.resource_guard.trim_process_working_set", lambda: trim_calls.append(1) or True)

    store = queue_store.QueueStore(str(tmp_path / "queue.db"))
    try:
        w = worker.Worker(store, idle_model_unload_seconds=300.0)
        w._clock = lambda: fake_now[0]
        w._last_job_finished_at = 1000.0

        # Before 300s idle threshold: model stays warm.
        fake_now[0] = 1299.0
        assert w._maybe_unload_idle_model() is False
        assert run_engine.has_loaded_model() is True
        assert unload_calls == []

        # At 300s idle threshold: model is unloaded and working set trimmed.
        fake_now[0] = 1300.0
        assert w._maybe_unload_idle_model() is True
        assert run_engine.has_loaded_model() is False
        assert unload_calls == [{"to_cpu": False}]
        assert len(trim_calls) == 1
        assert w._last_job_finished_at is None

        # Subsequent idle tick is a no-op.
        fake_now[0] = 2000.0
        assert w._maybe_unload_idle_model() is False
        assert len(trim_calls) == 1
    finally:
        run_engine.clear_model_cache()
        store.close()


def test_worker_passes_epoch_and_aborts_cleanly_on_lease_lost(tmp_path, monkeypatch):
    class FakeLeaseLostError(queue_store.QueueStoreError):
        pass

    monkeypatch.setattr(queue_store, "LeaseLostError", FakeLeaseLostError, raising=False)
    monkeypatch.setattr(worker.queue_store, "LeaseLostError", FakeLeaseLostError, raising=False)

    recorded: dict[str, list] = {
        "heartbeat": [], "progress": [], "status": [], "manifest": [], "stage_metadata": [],
    }

    class FakeStore:
        db_path = ":memory:"

        def is_cancel_requested(self, _job_id):
            return False

        def set_stage_metadata(self, job_id, _changes, *, worker_id=None, epoch=None):
            recorded["stage_metadata"].append((job_id, worker_id, epoch))
            return None

        def heartbeat(self, job_id, worker_id, *, epoch=None):
            recorded["heartbeat"].append((job_id, worker_id, epoch))
            return True

        def update_progress(self, job_id, value, worker_id, *, epoch=None):
            recorded["progress"].append((job_id, value, worker_id, epoch))
            raise FakeLeaseLostError("epoch changed")

        def update_status(self, job_id, status, error, *, worker_id=None, epoch=None):
            recorded["status"].append((job_id, status, worker_id, epoch))

        def save_manifest(self, manifest, *, worker_id=None, epoch=None):
            recorded["manifest"].append((manifest["job_id"], worker_id, epoch))

    def fake_run(*_args, progress, cancel_check, **_kwargs):
        progress(0.25)
        assert cancel_check() is True
        raise EngineError("cancelled", "lease lost")

    fake_run_engine_mod = SimpleNamespace(run=fake_run)
    monkeypatch.setitem(sys.modules, "run_engine", fake_run_engine_mod)

    w = worker.Worker(FakeStore(), worker_id="w-main", heartbeat_interval=0.5)
    job = {
        "id": "job-epoch-1",
        "source_path": str(tmp_path / "a.wav"),
        "output_dir": str(tmp_path / "out"),
        "whisper_model": "tiny",
        "device": "cpu",
        "language": "zh",
        "epoch": 7,
    }
    w._run_job(job, worker_id="w-main-s0-abc123")

    assert recorded["stage_metadata"] == [("job-epoch-1", "w-main-s0-abc123", 7)]
    assert recorded["progress"] == [("job-epoch-1", 0.25, "w-main-s0-abc123", 7)]
    # Lease lost must NEVER overwrite job terminal status or manifest!
    assert recorded["status"] == []
    assert recorded["manifest"] == []


def test_worker_real_queue_store_epoch_isolation_prevents_stale_overwrite(tmp_path, monkeypatch):
    """End-to-end with real QueueStore: stale worker (epoch 1) aborts cleanly when epoch 2 is claimed."""
    from datetime import datetime

    store = queue_store.QueueStore(str(tmp_path / "queue.db"))
    try:
        now_iso = datetime.now().isoformat(timespec="seconds")
        source = tmp_path / "sample.wav"
        source.write_bytes(b"RIFF-test")
        out_dir = tmp_path / "out"
        job_id = "abcdef123456"
        store.enqueue({
            "id": job_id,
            "source_path": str(source),
            "output_dir": str(out_dir),
            "status": "queued",
            "whisper_model": "tiny",
            "device": "cpu",
            "language": "zh",
            "content_mode": "raw",
            "created_at": now_iso,
            "updated_at": now_iso,
        })
        claimed_v1 = store.claim_next("worker-old")
        assert claimed_v1 is not None and claimed_v1["epoch"] == 1

        # Simulate lease expiry + new worker claiming epoch 2 while old worker is mid-run.
        def fake_run(*_args, progress, **_kwargs):
            store.recover_stale_jobs(0.0)
            claimed_v2 = store.claim_next("worker-new")
            assert claimed_v2 is not None and claimed_v2["epoch"] == 2
            progress(0.5)  # Must raise LeaseLostError on epoch=1
            raise AssertionError("stale worker progress should have raised LeaseLostError")

        monkeypatch.setitem(sys.modules, "run_engine", SimpleNamespace(run=fake_run))
        stale_worker = worker.Worker(store, worker_id="worker-old", heartbeat_interval=5.0)
        stale_worker._run_job(claimed_v1)

        # Job must remain owned by worker-new at epoch 2, still running!
        current = store.get_job(job_id)
        assert current is not None
        assert current["status"] == "running"
        assert current["worker_id"] == "worker-new"
        assert current["epoch"] == 2
        assert store.get_manifest(job_id) is None
    finally:
        store.close()


def test_worker_concurrent_assigns_unique_slot_worker_ids(tmp_path, monkeypatch):
    claimed_ids: list[str] = []
    ran_ids: list[str] = []
    done_event = threading.Event()
    jobs_to_serve = [
        {"id": "j1", "source_path": str(tmp_path / "1.wav"), "output_dir": str(tmp_path), "whisper_model": "tiny", "device": "cpu", "language": "zh"},
        {"id": "j2", "source_path": str(tmp_path / "2.wav"), "output_dir": str(tmp_path), "whisper_model": "tiny", "device": "cpu", "language": "zh"},
    ]
    lock = threading.Lock()

    class FakeStore:
        db_path = ":memory:"

        def recover_stale_jobs(self, _timeout):
            return []

        def waiting_models(self):
            return []

        def claim_next(self, wid):
            with lock:
                if not jobs_to_serve:
                    return None
                claimed_ids.append(wid)
                return jobs_to_serve.pop(0)

    w = worker.Worker(FakeStore(), worker_id="poolw", concurrency=2, poll=0.02)

    def fake_run_job(job, *, worker_id=None):
        with lock:
            ran_ids.append(str(worker_id))
            if len(ran_ids) == 2:
                w._request_stop()
                done_event.set()

    monkeypatch.setattr(w, "_run_job", fake_run_job)
    w._run_forever_concurrent()
    assert done_event.is_set()
    assert len(claimed_ids) == 2
    assert len(set(claimed_ids)) == 2
    assert all(wid.startswith("poolw-s") for wid in claimed_ids)
    assert set(ran_ids) == set(claimed_ids)


# ---------------------------- 8. Windows process tree kill on forced worker stop
def test_process_manager_stop_kills_windows_process_tree_on_timeout(monkeypatch):
    calls: list[tuple[list[str], dict]] = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(process_manager.os, "name", "nt")
    monkeypatch.setattr(process_manager, "_signal_windows_worker_stop_event", lambda _pid: 1234)
    monkeypatch.setattr(process_manager, "_close_windows_stop_event", lambda _h: None)
    monkeypatch.setattr(process_manager.subprocess, "run", fake_run)

    proc = mock.Mock()
    proc.pid = 43210
    proc.poll.side_effect = [None, 1]
    proc.wait.side_effect = [subprocess.TimeoutExpired(["worker"], 1.0), 1]

    manager = process_manager.WorkerProcessManager(["worker"], auto_restart=False)
    with manager._lock:
        manager._process = proc

    assert manager.stop(timeout=1.0) is True
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert Path(cmd[0]).is_absolute() and cmd[0].lower().endswith("taskkill.exe")
    assert cmd[1:] == ["/PID", "43210", "/T", "/F"]
    assert kwargs.get("creationflags") == getattr(subprocess, "CREATE_NO_WINDOW", 0)


# -------------------- 9. Round 3 Red-Team Regression Tests (P0/P1/P2)
def test_concurrent_curb_now_and_push_state_never_deadlock(tmp_path: Path):
    """P0-1: guard._lock must never form an AB-BA deadlock with Bridge._lock."""
    from app.bridge import Bridge
    from app.controller import AppController
    from app.resource_guard import ResourceGuard

    store = SettingsStore(base_dir=tmp_path / "data")
    ctrl = AppController(store)
    pushed: list[str] = []
    window = SimpleNamespace(evaluate_js=lambda js: pushed.append(js))
    worker_state = {"running": True}
    api_state = {"running": True}
    fake_worker = SimpleNamespace(
        running=True,
        pid=999,
        start=lambda: worker_state.__setitem__("running", True),
        stop=lambda: worker_state.__setitem__("running", False),
    )

    bridge = Bridge(
        ctrl,
        fake_worker,
        store,
        window_provider=lambda: window,
        on_quit=lambda: None,
    )

    def reclaim_all():
        # Deliberately yield to widen the race window against bridge.push_state().
        time.sleep(0.002)
        ctrl.reclaim_memory()
        bridge.reclaim_postprocess_memory()

    guard = ResourceGuard(
        settings_provider=lambda: ctrl.settings,
        busy_probe=lambda: (False, []),
        pending_transcription_probe=ctrl.has_pending_transcription,
        worker_running_probe=lambda: worker_state["running"],
        stop_worker=lambda: worker_state.__setitem__("running", False),
        start_worker=lambda: worker_state.__setitem__("running", True),
        local_api_running_probe=lambda: api_state["running"],
        stop_local_api=lambda: api_state.__setitem__("running", False),
        start_local_api=lambda: (api_state.__setitem__("running", True) or True),
        reclaim_memory=reclaim_all,
    )
    bridge.set_resource_guard(guard)
    ctrl.set_work_enqueued_callback(guard.on_work_enqueued)

    errors: list[Exception] = []
    stop = threading.Event()

    def _curb_loop():
        try:
            for _ in range(15):
                guard.curb_now("standard")
                guard.wake(start_worker=True, reason="manual")
        except Exception as exc:
            errors.append(exc)
        finally:
            stop.set()

    def _push_loop():
        try:
            while not stop.is_set():
                bridge.push_state()
                bridge.get_bootstrap()
                bridge.get_resource_status(include_history=False)
        except Exception as exc:
            errors.append(exc)

    try:
        t1 = threading.Thread(target=_curb_loop, daemon=True)
        t2 = threading.Thread(target=_push_loop, daemon=True)
        t1.start()
        t2.start()
        t1.join(timeout=10.0)
        t2.join(timeout=10.0)
        assert not t1.is_alive() and not t2.is_alive(), "AB-BA deadlock between curb_now and push_state!"
        assert errors == []

        # Also verify controller._emit_work_enqueued runs AFTER media_action_lock is released.
        lock_free_in_cb: list[bool] = []

        def _probe_lock_from_other_thread(kind: str = "transcription"):
            box: list[bool] = []

            def _check():
                got = ctrl.media_action_lock.acquire(blocking=False)
                if got:
                    ctrl.media_action_lock.release()
                box.append(got)

            probe = threading.Thread(target=_check)
            probe.start()
            probe.join(timeout=2.0)
            lock_free_in_cb.append(bool(box and box[0]))

        ctrl.set_work_enqueued_callback(_probe_lock_from_other_thread)
        clip = tmp_path / "clip.mp4"
        clip.write_bytes(b"video-bytes")
        mid = ctrl.import_files([str(clip)])[0].item["id"]
        assert ctrl.enqueue_media([mid]).created
        assert lock_free_in_cb == [True], "media_action_lock must be released before _emit_work_enqueued"
    finally:
        ctrl.close()


def test_controller_close_skips_closing_while_media_action_lock_held(tmp_path: Path):
    """P1-5: controller.close() must not close shared DBs while a writer holds media_action_lock."""
    from app.controller import AppController

    ctrl = AppController(SettingsStore(base_dir=tmp_path / "data"))
    held = threading.Event()
    release = threading.Event()

    def _hold():
        with ctrl.media_action_lock:
            held.set()
            release.wait(5.0)
            # Connection must remain open while inside media_action_lock!
            assert ctrl.queue.list_jobs() == []

    holder = threading.Thread(target=_hold, daemon=True)
    holder.start()
    assert held.wait(2.0)
    try:
        ctrl.close(lock_timeout=0.05)
        release.set()
        holder.join(timeout=2.0)
        assert not holder.is_alive()
    finally:
        release.set()
        holder.join(timeout=2.0)
        ctrl.close()


def test_toast_kill_proc_closes_stdout_and_waits_after_kill():
    """P2-2: _kill_proc must reap killed process and close proc.stdout."""
    events: list[str] = []

    class StubPipe:
        def __init__(self, name: str):
            self.name = name
            self.closed = False

        def write(self, _text: str):
            pass

        def flush(self):
            pass

        def close(self):
            self.closed = True
            events.append(f"close:{self.name}")

    class StubProc:
        def __init__(self):
            self.stdin = StubPipe("stdin")
            self.stdout = StubPipe("stdout")
            self._waits = 0

        def wait(self, timeout=None):
            self._waits += 1
            events.append(f"wait:{self._waits}")
            if self._waits == 1:
                raise subprocess.TimeoutExpired(["powershell"], timeout or 1.0)
            return -9

        def kill(self):
            events.append("kill")

    proc = StubProc()
    native_notifications._PersistentToastWorker._kill_proc(proc)
    assert proc.stdout.closed is True
    assert "kill" in events
    assert events.index("wait:2") > events.index("kill")


def test_worker_stale_epoch_fenced_before_commit_output_dir(tmp_path: Path, monkeypatch):
    """P1-2: stale worker is blocked right before _commit_output_dir so live output is untouched."""
    from datetime import datetime

    store = queue_store.QueueStore(str(tmp_path / "queue.db"))
    try:
        now_iso = datetime.now().isoformat(timespec="seconds")
        source = tmp_path / "sample.wav"
        source.write_bytes(b"RIFF-audio")
        out_dir = tmp_path / "out"
        job_id = "deadbeef1234"
        live_dir = out_dir / job_id
        live_dir.mkdir(parents=True, exist_ok=True)
        live_final = live_dir / "sample.md"
        live_final.write_text("EPOCH-2 LIVE OUTPUT", encoding="utf-8")

        store.enqueue({
            "id": job_id,
            "source_path": str(source),
            "output_dir": str(out_dir),
            "status": "queued",
            "whisper_model": "tiny",
            "device": "cpu",
            "language": "zh",
            "content_mode": "raw",
            "created_at": now_iso,
            "updated_at": now_iso,
        })
        claimed_v1 = store.claim_next("worker-old")
        assert claimed_v1 is not None and claimed_v1["epoch"] == 1

        # Let run_engine.run execute up to pre_commit_check, after epoch 2 took over!
        monkeypatch.setattr(run_engine.dll, "add_runtime_dll_dirs", lambda: None)
        monkeypatch.setattr(run_engine.audio, "is_audio_file", lambda _p: True)

        def fake_transcribe(*_a, **_kw):
            # Take over lease as worker-new (epoch 2) right before commit!
            store.recover_stale_jobs(0.0)
            claimed_v2 = store.claim_next("worker-new")
            assert claimed_v2 is not None and claimed_v2["epoch"] == 2
            return (
                {
                    "backend": "faster-whisper",
                    "model": "tiny",
                    "language": "zh",
                    "duration_sec": 1.0,
                    "text": "STALE EPOCH-1 OUTPUT",
                    "segments": [],
                },
                "cpu",
            )

        monkeypatch.setattr(run_engine, "_transcribe_with_device_fallback", fake_transcribe)
        monkeypatch.setitem(sys.modules, "run_engine", run_engine)

        stale_worker = worker.Worker(store, worker_id="worker-old", heartbeat_interval=60.0)
        stale_worker._run_job(claimed_v1)

        # Live output dir and DB state MUST remain untouched!
        assert live_final.read_text(encoding="utf-8") == "EPOCH-2 LIVE OUTPUT"
        cur = store.get_job(job_id)
        assert cur is not None and cur["epoch"] == 2 and cur["worker_id"] == "worker-new"
        assert cur["status"] == "running"
    finally:
        store.close()
