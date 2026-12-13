# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Unit and integration tests for timed/idle local service and memory curbing."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.bridge import Bridge
from app.controller import AppController
from app.desktop_web import WebDesktopApp, _instance_event_names
from app.download_coordinator import DownloadCoordinator
from app.media_preview import MediaPreviewServer
from app.resource_guard import ResourceGuard
from app.run_engine import _load_model_cached, clear_model_cache
from app.tray import TrayController
from engine.settings import CURRENT_SETTINGS_VERSION, SettingsStore, SettingsValidationError


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_guard_harness(
    *,
    idle_curb_minutes: int = 15,
    idle_curb_mode: str = "standard",
    local_api_enabled: bool = True,
    worker_running: bool = True,
    local_api_running: bool = True,
    media_preview_running: bool = True,
    busy: bool = False,
    pending_transcription: bool = False,
):
    clock = FakeClock(1000.0)
    wall = FakeClock(1760000000.0)
    state = {
        "settings": {
            "idle_curb_minutes": idle_curb_minutes,
            "idle_curb_mode": idle_curb_mode,
            "local_api_enabled": local_api_enabled,
        },
        "worker_running": worker_running,
        "local_api_running": local_api_running,
        "media_preview_running": media_preview_running,
        "busy": busy,
        "busy_reasons": ["active_transcription"] if busy else [],
        "pending_transcription": pending_transcription,
        "download_standby": False,
        "reclaimed": 0,
        "webview_suspended": 0,
        "events": [],
        "calls": [],
    }

    def stop_worker():
        state["calls"].append("stop_worker")
        state["worker_running"] = False

    def start_worker():
        state["calls"].append("start_worker")
        state["worker_running"] = True

    def stop_local_api():
        state["calls"].append("stop_local_api")
        state["local_api_running"] = False

    def start_local_api():
        state["calls"].append("start_local_api")
        state["local_api_running"] = True
        return True

    def close_preview():
        state["calls"].append("close_preview")
        state["media_preview_running"] = False

    def set_standby(enabled: bool):
        state["calls"].append(f"standby:{enabled}")
        state["download_standby"] = bool(enabled)

    def reclaim():
        state["calls"].append("reclaim")
        state["reclaimed"] += 1

    def suspend_webview():
        state["calls"].append("suspend_webview")
        state["webview_suspended"] += 1
        return True

    guard = ResourceGuard(
        settings_provider=lambda: state["settings"],
        busy_probe=lambda: (state["busy"], list(state["busy_reasons"])),
        pending_transcription_probe=lambda: state["pending_transcription"],
        worker_running_probe=lambda: state["worker_running"],
        stop_worker=stop_worker,
        start_worker=start_worker,
        local_api_running_probe=lambda: state["local_api_running"],
        stop_local_api=stop_local_api,
        start_local_api=start_local_api,
        set_download_standby=set_standby,
        media_preview_running_probe=lambda: state["media_preview_running"],
        close_media_preview=close_preview,
        reclaim_memory=reclaim,
        suspend_hidden_webview=suspend_webview,
        on_state_change=lambda snap: state["events"].append(snap),
        clock=clock,
        wall_clock=wall,
    )
    return guard, state, clock, wall


# ------------------------------------------------------------------ Settings
def test_settings_defaults_validation_and_v20_compatibility(tmp_path: Path):
    assert CURRENT_SETTINGS_VERSION == 20
    settings_path = tmp_path / "settings.json"
    # Simulate an existing v20 settings file written before this feature existed.
    settings_path.write_text(
        json.dumps({"schema_version": 20, "theme": "paper"}, ensure_ascii=False),
        encoding="utf-8",
    )
    store = SettingsStore(base_dir=tmp_path)
    loaded = store.load()
    assert loaded["idle_curb_minutes"] == 15
    assert loaded["idle_curb_mode"] == "standard"
    assert loaded["theme"] == "paper"

    updated = store.update(idle_curb_minutes=30, idle_curb_mode="deep")
    assert updated["idle_curb_minutes"] == 30
    assert updated["idle_curb_mode"] == "deep"

    reloaded = SettingsStore(base_dir=tmp_path).load()
    assert reloaded["idle_curb_minutes"] == 30
    assert reloaded["idle_curb_mode"] == "deep"

    with pytest.raises((ValueError, SettingsValidationError)):
        store.update(idle_curb_minutes=-1)
    with pytest.raises((ValueError, SettingsValidationError)):
        store.update(idle_curb_minutes=1441)
    with pytest.raises((ValueError, SettingsValidationError)):
        store.update(idle_curb_minutes=True)
    with pytest.raises((ValueError, SettingsValidationError)):
        store.update(idle_curb_mode="hibernate")


# ---------------------------------------------------------- Idle & Busy Guard
def test_idle_auto_curb_standard_mode_triggers_after_timeout():
    guard, state, clock, _ = make_guard_harness(idle_curb_minutes=15, idle_curb_mode="standard")

    clock.advance(14 * 60 + 59)
    assert guard.tick() == "noop"
    assert guard.is_curbed is False
    assert state["worker_running"] is True

    clock.advance(1)
    assert guard.tick() == "idle_curbed:standard"
    assert guard.is_curbed is True
    assert guard.worker_idle_suspended is True
    assert guard.local_api_idle_suspended is False
    assert state["worker_running"] is False
    assert state["media_preview_running"] is False
    assert state["local_api_running"] is True
    assert state["download_standby"] is True
    assert state["reclaimed"] == 1
    assert state["webview_suspended"] == 1

    snap = guard.status()
    assert snap["state"] == "curbed"
    assert snap["curb_level"] == "standard"
    assert snap["curb_count"] == 1


def test_idle_auto_curb_disabled_when_minutes_zero():
    guard, state, clock, _ = make_guard_harness(idle_curb_minutes=0)
    clock.advance(7200)
    assert guard.tick() == "noop"
    assert guard.is_curbed is False
    assert state["worker_running"] is True


def test_busy_work_prevents_curb_and_defers_manual_curb_until_idle():
    guard, state, clock, _ = make_guard_harness(idle_curb_minutes=10, busy=True)

    # Even after 20 minutes, busy work never gets interrupted.
    clock.advance(20 * 60)
    assert guard.tick() == "noop"
    assert guard.is_curbed is False
    assert state["worker_running"] is True

    # Manual curb while busy arms pending_curb without killing active work.
    res = guard.curb_now("standard")
    assert res["ok"] is True
    assert res["deferred"] is True
    assert res["state"] == "pending_curb"
    assert state["worker_running"] is True

    # Still busy -> stays deferred.
    clock.advance(5)
    assert guard.tick() == "noop"
    assert state["worker_running"] is True

    # Once work completes -> curbs on next tick.
    state["busy"] = False
    state["busy_reasons"] = []
    assert guard.tick() == "curbed:standard"
    assert guard.is_curbed is True
    assert state["worker_running"] is False


# --------------------------------------------------------- Timed Active Window
def test_timed_active_window_wakes_and_curbs_on_expiry_and_defers_if_busy():
    guard, state, clock, _ = make_guard_harness(idle_curb_minutes=0, idle_curb_mode="deep")
    # Curb deeply first.
    first = guard.curb_now("deep")
    assert first["curbed"] is True
    assert state["worker_running"] is False
    assert state["local_api_running"] is False

    # Arm 30-min timed window -> wakes both services immediately.
    armed = guard.arm_service_window(30)
    assert armed["ok"] is True
    assert armed["state"] == "window_active"
    assert armed["window_minutes"] == 30
    assert armed["window_remaining_minutes"] == 30
    assert state["worker_running"] is True
    assert state["local_api_running"] is True

    # Mid-window tick does not curb.
    clock.advance(29 * 60)
    assert guard.tick() == "noop"
    assert guard.is_curbed is False

    # Busy at expiry -> defers cleanly instead of killing active work.
    state["busy"] = True
    state["busy_reasons"] = ["active_download"]
    clock.advance(60)
    assert guard.tick() == "deferred_curb"
    assert guard.status()["state"] == "pending_curb"
    assert state["worker_running"] is True

    # Idle after busy -> executes deep curb.
    state["busy"] = False
    state["busy_reasons"] = []
    assert guard.tick() == "curbed:deep"
    assert guard.is_curbed is True
    assert state["worker_running"] is False
    assert state["local_api_running"] is False


def test_timed_window_cancel_and_validation():
    guard, state, clock, _ = make_guard_harness(idle_curb_minutes=15)
    assert guard.arm_service_window(True)["ok"] is False
    assert guard.arm_service_window(4)["ok"] is False
    assert guard.arm_service_window(481)["ok"] is False

    armed = guard.arm_service_window(15)
    assert armed["ok"] is True
    assert armed["state"] == "window_active"

    cancelled = guard.arm_service_window(0)
    assert cancelled["ok"] is True
    assert cancelled["state"] == "active"
    assert cancelled["window_minutes"] == 0

    clock.advance(14 * 60)
    assert guard.tick() == "noop"
    assert guard.is_curbed is False


# -------------------------------------------- Deep Curb & Selective Auto-Wake
def test_deep_curb_window_show_wakes_api_without_forcing_worker():
    guard, state, _, _ = make_guard_harness(idle_curb_mode="deep")
    guard.curb_now("deep")
    assert state["worker_running"] is False
    assert state["local_api_running"] is False
    assert guard.status()["curb_level"] == "deep"

    # Reopening window restores LocalApi (extension ready) but keeps Worker asleep.
    guard.on_window_shown()
    assert state["local_api_running"] is True
    assert state["worker_running"] is False
    assert guard.status()["curb_level"] == "standard"

    # New transcription work auto-wakes the auto-suspended Worker.
    assert guard.on_work_enqueued(kind="transcription") is True
    assert state["worker_running"] is True
    assert guard.is_curbed is False


def test_tick_auto_wakes_suspended_worker_for_pending_transcription_but_respects_manual_stop():
    guard, state, _, _ = make_guard_harness()
    guard.curb_now("standard")
    assert guard.worker_idle_suspended is True
    assert state["worker_running"] is False

    state["pending_transcription"] = True
    assert guard.tick() == "woke_for_transcription"
    assert state["worker_running"] is True
    assert guard.is_curbed is False

    # User explicitly stops Worker -> auto-wake must NOT override manual stop.
    state["pending_transcription"] = False
    state["worker_running"] = False
    guard.on_user_worker_toggle(False)
    state["pending_transcription"] = True
    assert guard.on_work_enqueued(kind="transcription") is False
    assert guard.tick() == "noop"
    assert state["worker_running"] is False

    # Manual wake restores Worker explicitly.
    woke = guard.wake(start_worker=True, reason="manual")
    assert woke["ok"] is True
    assert state["worker_running"] is True


def test_push_snapshot_is_stable_across_idle_seconds():
    guard, _, clock, _ = make_guard_harness(idle_curb_minutes=15)
    snap1 = guard.push_snapshot()
    clock.advance(17)
    snap2 = guard.push_snapshot()
    assert snap1 == snap2
    assert "idle_remaining_seconds" not in snap1
    assert "window_remaining_seconds" not in snap1


# ----------------------------------------- Component-level Resource Fixes
def test_run_engine_model_cache_capped_to_one():
    assert _load_model_cached.cache_info().maxsize == 1
    clear_model_cache()


def test_media_preview_bounds_cover_cache_and_clears_on_stop(tmp_path: Path):
    preview = MediaPreviewServer(media_store=SimpleNamespace(), cache_dir=tmp_path / "covers")
    assert preview.running is False
    for i in range(600):
        preview._covers[f"key-{i}"] = threading.Lock()
    preview._failed_covers.update(f"fail-{i}" for i in range(600))
    preview.stop()
    assert preview._covers == {}
    assert preview._failed_covers == set()
    assert preview._task_covers == {}


def test_download_coordinator_standby_and_instant_wake(tmp_path: Path):
    ctrl = AppController(SettingsStore(base_dir=tmp_path))
    try:
        coord = DownloadCoordinator(ctrl)
        coord.set_standby(True)
        assert coord._standby is True
        coord.wake()
        assert coord._wake.is_set()
        coord.set_standby(False)
        assert coord._standby is False
    finally:
        ctrl.close()


def test_controller_reclaim_memory_and_work_callback(tmp_path: Path):
    ctrl = AppController(SettingsStore(base_dir=tmp_path))
    try:
        enqueued_events: list[str] = []
        ctrl.set_work_enqueued_callback(lambda kind: enqueued_events.append(kind))
        assert ctrl.has_pending_transcription() is False
        assert ctrl.has_active_downloads() is False
        ctrl.reclaim_memory()

        sample = tmp_path / "clip.mp4"
        sample.write_bytes(b"0" * 64)
        media_items = ctrl.import_files([str(sample)])
        result = ctrl.enqueue_media([entry.item["id"] for entry in media_items])
        assert len(result.created) == 1
        assert enqueued_events == ["transcription"]
        assert ctrl.has_pending_transcription() is True
        ctrl.reclaim_memory()
    finally:
        ctrl.close()


# ----------------------------------------------- Bridge, Desktop & Tray Wiring
def test_bridge_resource_rpcs_worker_sleep_label_and_idle_push_digest(tmp_path: Path):
    store = SettingsStore(base_dir=tmp_path)
    ctrl = AppController(store)
    api_state = {"running": True}
    worker_state = {"running": True}
    guard = ResourceGuard(
        settings_provider=store.load,
        busy_probe=lambda: (False, []),
        pending_transcription_probe=ctrl.has_pending_transcription,
        worker_running_probe=lambda: worker_state["running"],
        stop_worker=lambda: worker_state.__setitem__("running", False),
        start_worker=lambda: worker_state.__setitem__("running", True),
        local_api_running_probe=lambda: api_state["running"],
        stop_local_api=lambda: api_state.__setitem__("running", False),
        start_local_api=lambda: (api_state.__setitem__("running", True) or True),
    )

    class FakeWorker:
        @property
        def running(self):
            return worker_state["running"]

        @property
        def is_running(self):
            return worker_state["running"]

        def start(self):
            worker_state["running"] = True

        def stop(self):
            worker_state["running"] = False

    class FakeApi:
        port = 18765

        @property
        def running(self):
            return api_state["running"]

        @property
        def is_running(self):
            return api_state["running"]

        def begin_pairing(self, seconds=300):
            return seconds

    pushed: list[str] = []
    fake_window = SimpleNamespace(evaluate_js=lambda js: pushed.append(js))
    bridge = Bridge(
        ctrl,
        FakeWorker(),
        store,
        lambda: fake_window,
        lambda: None,
        local_api_provider=lambda: FakeApi(),
        resource_guard=guard,
    )
    try:
        boot = bridge.get_bootstrap()
        assert boot["resources"]["state"] == "active"

        # Push state twice while idle -> second push is skipped (digest unchanged).
        bridge.push_state()
        bridge.push_state()
        assert len(pushed) == 1

        # Standard curb shows "Worker 已休眠".
        curbed = bridge.curb_resources_now("standard")
        assert curbed["ok"] is True
        assert curbed["curbed"] is True
        ws = bridge.get_worker()
        assert ws["running"] is False
        assert ws["idle_suspended"] is True
        assert ws["label"] == "Worker 已休眠"

        # Timed window RPC.
        windowed = bridge.arm_service_window(30, "deep")
        assert windowed["ok"] is True
        assert windowed["state"] == "window_active"
        assert bridge.get_resource_status()["window_minutes"] == 30

        # Deep curb stops LocalApi; begin_browser_pairing wakes LocalApi cleanly.
        deep = bridge.curb_resources_now("deep")
        assert deep["ok"] is True
        assert api_state["running"] is False
        pair = bridge.begin_browser_pairing()
        assert pair["ok"] is True
        assert api_state["running"] is True

        # Manual wake restores everything.
        woke = bridge.wake_local_services()
        assert woke["ok"] is True
        assert worker_state["running"] is True
    finally:
        ctrl.close()


def test_desktop_instance_event_names_and_notification_loop_wake(tmp_path: Path):
    show_a, wake_a = _instance_event_names(tmp_path / "a")
    show_b, wake_b = _instance_event_names(tmp_path / "b")
    assert show_a != wake_a
    assert show_a != show_b
    assert show_a.startswith("Local\\FoilPageShow-")
    assert wake_a.startswith("Local\\FoilPageWake-")

    # Notification loop ticks guard and wakes immediately via guard.wake_event.
    guard, _, _, _ = make_guard_harness()
    guard.curb_now("standard")
    guard.wake_event.clear()
    app = object.__new__(WebDesktopApp)
    app._notification_stop = threading.Event()
    app._close_lock = threading.RLock()
    app._closed = False
    app._notification_events = []
    app.resource_guard = guard
    app._notifications = SimpleNamespace(update=lambda tasks, enabled=True: [])
    app.bridge = SimpleNamespace(
        get_notification_tasks=lambda: [],
        sync_subscription_in_background=lambda: None,
        sync_product_notifications_in_background=lambda: None,
    )
    app.controller = SimpleNamespace(
        settings={},
        media_action_lock=threading.RLock(),
        failed_task_retention=SimpleNamespace(run_if_due=lambda s: None),
        storage_retention=SimpleNamespace(run_if_due=lambda *a, **kw: None),
    )
    app._plan_expiry_notice_once = lambda: None

    ticks: list[float] = []
    orig_tick = guard.tick

    def counting_tick():
        ticks.append(time.monotonic())
        if len(ticks) >= 2:
            app._notification_stop.set()
            guard.wake_event.set()
        return orig_tick()

    guard.tick = counting_tick  # type: ignore[method-assign]
    t = threading.Thread(target=app._notification_loop, daemon=True)
    t.start()
    time.sleep(0.05)
    guard.wake_event.set()
    time.sleep(0.05)
    guard.wake_event.set()
    t.join(timeout=2.0)
    assert not t.is_alive()
    assert len(ticks) >= 2


def test_tray_controller_accepts_curb_and_wake_callbacks(tmp_path: Path):
    called: list[str] = []
    tray = TrayController(
        icon_path=tmp_path / "icon.ico",
        show=lambda: called.append("show"),
        quit_app=lambda: called.append("quit"),
        curb_resources=lambda: called.append("curb"),
        wake_services=lambda: called.append("wake"),
    )
    assert tray.curb_resources is not None
    assert tray.wake_services is not None
