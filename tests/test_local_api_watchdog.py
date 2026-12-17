# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Use real, isolated HTTP sockets and deliberately stall the accept loop."""
import http.client
import json
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest

from app import local_api
from app.desktop_web import WebDesktopApp
from app.tray import TrayController
from test_download_pipeline import FakeAdapter, wait_for
from test_local_api import ORIGIN, OTHER_ORIGIN, call, upgrade_extension_events


def eventually(condition):
    deadline = time.monotonic() + 5
    while not condition():
        if time.monotonic() >= deadline:
            raise AssertionError("local API did not reach expected state")
        time.sleep(0.01)


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    monkeypatch.setattr("app.desktop_web.register_identity", lambda *_: False)
    monkeypatch.setattr(TrayController, "start", lambda self: False)
    monkeypatch.setattr("app.desktop_web.LocalApiServer", partial(local_api.LocalApiServer, port=0))
    monkeypatch.setattr(local_api.ClientConfigStore, "start", lambda *_: None)
    monkeypatch.setattr(local_api, "_PROBE_INTERVAL", 0.12)
    monkeypatch.setattr(local_api, "_PROBE_TIMEOUT", 0.15)
    monkeypatch.setattr(local_api, "_PROBE_RETRY", 0.04)
    app = WebDesktopApp(data_dir=str(tmp_path), start_worker=False, create_window=False)
    app._quit_watchdog_armed = True
    try:
        eventually(lambda: app.local_api.watchdog_status == "online")
        yield app
    finally:
        app._close()


def test_pairing_waiting_on_import_does_not_block_guard_or_health(desktop):
    api = desktop.local_api
    owner = api._server
    api.begin_pairing()
    with ThreadPoolExecutor(max_workers=3) as pool:
        with desktop.controller.media_action_lock:
            # A real pairing save waits for the same lock a media import holds
            # while notifying the guard of a newly queued transcription.
            paired = pool.submit(call, api, "POST", "/v1/pair", origin=ORIGIN)
            eventually(api._pairing_lock.locked)
            concurrent = pool.submit(call, api, "POST", "/v1/pair", origin=OTHER_ORIGIN)
            assert pool.submit(desktop.resource_guard.tick).result(timeout=1) == "noop"
            assert api.pairing_active
            assert api._probe_listener(owner)
            assert not call(api, "GET", "/health")[1]["configured"]
            desktop.resource_guard.on_work_enqueued(kind="transcription")
        assert paired.result(timeout=3)[0] == 200
        assert concurrent.result(timeout=3)[0] == 403
    assert api._server is owner and not api.pairing_active
    assert api.origin_policy.origin == ORIGIN
    assert desktop.settings_store.load()["extension_origin"] == ORIGIN


def test_failed_origin_save_never_publishes_a_new_pairing():
    def fail(_origin):
        raise OSError("simulated write failure")

    first = local_api.OriginPolicy(pin=fail)
    with pytest.raises(OSError):
        first.authorize(ORIGIN)
    assert first.origin == ""
    existing = local_api.OriginPolicy(ORIGIN, pin=fail)
    with pytest.raises(OSError):
        existing.replace(OTHER_ORIGIN)
    assert existing.origin == ORIGIN


def test_stop_revokes_pairing_waiting_on_import_without_waiting_for_pairing_lock(desktop):
    api = desktop.local_api
    api.begin_pairing()
    with ThreadPoolExecutor(max_workers=2) as pool:
        with desktop.controller.media_action_lock:
            request = pool.submit(call, api, "POST", "/v1/pair", origin=ORIGIN)
            eventually(api._pairing_lock.locked)
            pool.submit(api.stop, timeout=0.5).result(timeout=2)
        assert request.result(timeout=2)[0] == 403
    assert not api.pairing_active
    assert not api.origin_policy.origin
    assert not desktop.settings_store.load()["extension_origin"]
    assert not api.begin_pairing()
    api.start()
    assert call(api, "POST", "/v1/pair", origin=ORIGIN)[0] == 403
    assert call(api, "POST", "/v1/setup", origin=ORIGIN)[0] == 403
    api.begin_pairing()
    assert call(api, "POST", "/v1/pair", origin=ORIGIN)[0] == 200


def test_agent_save_waits_for_media_without_blocking_extension_pin(desktop, monkeypatch):
    ctrl = desktop.controller
    revision = desktop.bridge.get_agent_settings()["revision"]
    original = ctrl.media_action_lock
    attempted = threading.Event()

    class ObservedLock:
        def __enter__(self):
            attempted.set()
            return original.__enter__()

        def __exit__(self, *args):
            return original.__exit__(*args)

    monkeypatch.setattr(ctrl, "media_action_lock", ObservedLock())
    with ThreadPoolExecutor(max_workers=1) as pool:
        with original:
            update = pool.submit(desktop.bridge.save_agent_settings, {"idle_curb_minutes": 120}, revision)
            assert attempted.wait(2)
            # A timed acquire makes an inverted lock order fail instead of
            # hanging the suite. The pin invalidates the waiting CAS update.
            assert ctrl._settings_lock.acquire(timeout=1)
            try:
                assert desktop.local_api.origin_policy.authorize(ORIGIN)
            finally:
                ctrl._settings_lock.release()
        assert update.result(timeout=3)["code"] == "revision_conflict"
    assert ctrl.settings["extension_origin"] == ORIGIN
    assert ctrl.settings["idle_curb_minutes"] == 15


def test_hung_listener_replaced_on_same_port_with_live_download_and_websocket(desktop, monkeypatch):
    api = desktop.local_api
    old, thread, address = api._server, api._thread, api.address
    worker = api.coordinator._thread
    downloading, allow_download = threading.Event(), threading.Event()
    stalled, release = threading.Event(), threading.Event()
    adapter = api.coordinator.adapter = FakeAdapter()
    download = adapter.download

    def pause_transfer(*args, **kwargs):
        downloading.set()
        assert allow_download.wait(10)
        return download(*args, **kwargs)

    def stall():
        stalled.set()
        release.wait(10)

    monkeypatch.setattr(adapter, "download", pause_transfer)
    assert api.origin_policy.authorize(ORIGIN)
    try:
        with socket.create_connection(address, timeout=3) as client, client.makefile("rb") as reader:
            assert b"101" in upgrade_extension_events(api, client, reader, ORIGIN, api.token)[0]
            status, data, _ = call(api, "POST", "/v1/downloads", token=api.token, body={
                "url": "https://www.bilibili.com/video/BV1watch",
                "options": {"transcribe_after_download": False},
            })
            assert status == 202 and downloading.wait(3)
            monkeypatch.setattr(old, "handle_request", stall)
            assert stalled.wait(2)
            eventually(lambda: api.watchdog_status == "unresponsive")
            assert thread.is_alive() and not api.healthy
            assert desktop.bridge.get_resource_status()["local_api_status"] == "unresponsive"
            eventually(lambda: api._server is not old and api.watchdog_status == "online")
            assert api.address == address and api._thread is not thread
            assert old.retired.is_set() and thread.is_alive()
            assert call(api, "GET", "/health")[0] == 200
            assert call(api, "GET", "/v1/downloads", token=api.token)[0] == 200
            assert api._notify_extension_clients({"type": "heartbeat"}) == 1
            assert reader.read(2)[0] == 0x81
            assert worker is api.coordinator._thread and worker.is_alive()
            assert not desktop.worker.running
            release.set()
            thread.join(1)
            assert not thread.is_alive()
            allow_download.set()
            job = wait_for(api.coordinator, data["job"]["id"], {"done", "failed"})
            assert job["status"] == "done" and len(adapter.rate_limits) == 1
    finally:
        release.set()
        allow_download.set()


def test_transient_misses_reset_and_no_recovery_during_restore_or_shutdown(desktop, monkeypatch):
    api = desktop.local_api
    old = api._server
    attempts = []

    def probe(_server):
        attempts.append(1)
        return len(attempts) % 3 == 0

    monkeypatch.setattr(api, "_probe_listener", probe)
    eventually(lambda: len(attempts) >= 7)
    assert api._server is old
    desktop.controller._backup_restore_blocked = True
    try:
        count = len(attempts)
        time.sleep(0.45)
        assert len(attempts) == count and api._server is old
    finally:
        desktop.controller._backup_restore_blocked = False
    desktop._notification_stop.set()
    time.sleep(0.3)
    assert len(attempts) == count and api._server is old


def test_dead_listener_does_not_displace_paired_client_on_exclusive_port(desktop):
    api = desktop.local_api
    address, worker = api.address, api.coordinator._thread
    api.port = address[1]
    assert api.origin_policy.authorize(ORIGIN)
    with socket.create_connection(address, timeout=3) as client, client.makefile("rb") as reader:
        assert b"101" in upgrade_extension_events(api, client, reader, ORIGIN, api.token)[0]
        eventually(lambda: bool(api._extension_clients))
        api._server.shutdown()
        api._thread.join(timeout=2)
        assert not api.running
        assert desktop.resource_guard.tick() == "recovered_local_api"
        eventually(lambda: api.watchdog_status == "online")
        assert api.address == address and api.coordinator._thread is worker
        assert api._notify_extension_clients({"type": "heartbeat"}) == 1
        assert reader.read(2)[0] == 0x81


def test_submission_queued_during_hang_and_replayed_after_timeout_runs_once(desktop, monkeypatch):
    api = desktop.local_api
    old = api._server
    stalled, release = threading.Event(), threading.Event()
    adapter = api.coordinator.adapter = FakeAdapter()
    request_id = "fixture-stalled-0000000001"
    packet = {"url": "https://www.bilibili.com/video/BV1replay", "client_request_id": request_id,
              "options": {"transcribe_after_download": False}}

    def stall():
        stalled.set()
        release.wait(10)

    monkeypatch.setattr(old, "handle_request", stall)
    client = http.client.HTTPConnection(*api.address, timeout=0.08)
    try:
        assert stalled.wait(2)
        client.request("POST", "/v1/downloads", json.dumps(packet), {
            "Authorization": f"Bearer {api.token}", "Content-Type": "application/json", "Origin": ORIGIN,
        })
        with pytest.raises(TimeoutError):
            client.getresponse()
        client.close()
        eventually(lambda: api._server is not old and api.watchdog_status == "online")
        # The original request was still in the retained socket backlog.
        find = desktop.controller.downloads.find_by_client_request_id
        eventually(lambda: find(request_id))
        first_id = find(request_id)["id"]
        status, replay, _ = call(api, "POST", "/v1/downloads", token=api.token, origin=ORIGIN, body=packet)
        assert status == 202 and replay["job"]["id"] == first_id
        assert wait_for(api.coordinator, first_id, {"done", "failed"})["status"] == "done"
        assert len(api.coordinator.store.list()) == len(adapter.rate_limits) == 1
    finally:
        release.set()
        client.close()


def test_stalled_health_dependency_is_bounded_and_does_not_churn_listeners(desktop, monkeypatch):
    api = desktop.local_api
    old = api._server
    release = threading.Event()
    calls = []
    real = api.client_config.snapshot

    def blocked_snapshot():
        calls.append(1)
        release.wait(8)
        return real()

    monkeypatch.setattr(api.client_config, "snapshot", blocked_snapshot)
    try:
        eventually(lambda: api._server is not old)
        replacement = api._server
        eventually(lambda: api.watchdog_status == "unresponsive")
        time.sleep(0.45)
        assert api._server is replacement
        assert len(calls) == 1
    finally:
        release.set()
    eventually(lambda: api.watchdog_status == "online")
    assert api._server is replacement and api.healthy


def test_late_failed_probe_cannot_undo_deep_curb_or_replace_new_generation(desktop, monkeypatch):
    api = desktop.local_api
    old = api._server
    blocked, release = threading.Event(), threading.Event()
    attempts = []
    real_probe = api._probe_listener

    def probe(server):
        if server is not old:
            return real_probe(server)
        attempts.append(1)
        if len(attempts) == 3:
            blocked.set()
            release.wait(8)
        return False

    monkeypatch.setattr(api, "_probe_listener", probe)
    try:
        assert blocked.wait(2)
        assert desktop.resource_guard.curb_now(mode="deep")["curbed"]
        assert not api.running
        assert desktop.bridge.get_resource_status()["local_api_status"] == "suspended"
        desktop.resource_guard.on_window_shown()
        current = api._server
        assert current is not old
    finally:
        release.set()
    eventually(lambda: api.watchdog_status == "online")
    assert api._server is current
    assert api._next_recovery == 0


def test_shutdown_of_a_stalled_accept_loop_is_bounded(desktop, monkeypatch):
    api = desktop.local_api
    listener, thread = api._server, api._thread
    stalled, release = threading.Event(), threading.Event()

    def stall():
        stalled.set()
        release.wait(5)

    monkeypatch.setattr(listener, "handle_request", stall)
    try:
        assert stalled.wait(2)
        start = time.monotonic()
        api.stop(timeout=0.15)
        assert time.monotonic() - start < 1.5
        assert api.watchdog_status == "stopped" and listener.retired.is_set()
    finally:
        release.set()
        thread.join(1)
    assert not thread.is_alive()
