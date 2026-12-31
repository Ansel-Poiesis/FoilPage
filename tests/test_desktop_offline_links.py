# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Local-only receipts, real loopback handoff and task navigation."""
import json
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest

from app import local_api
from app.bridge import Bridge
from app.controller import AppController
from app.download_coordinator import DownloadCoordinator
from engine.downloader import DownloadAdapterError
from engine.settings import SettingsStore
from test_download_pipeline import FakeAdapter, wait_for
from test_local_api import ORIGIN, OTHER_ORIGIN, call, upgrade_extension_events

PAGE = "https://www.douyin.com/video/1234567890123456"
SHORT = "https://v.douyin.com/short-id/"
MEDIA = "https://v3-web.douyinvod.com/video/tos/example.mp4?signature=fixture-secret"
BILI = "https://www.bilibili.com/video/BV1offline?p=2"


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    monkeypatch.setattr(local_api.ClientConfigStore, "start", lambda *_: None)
    monkeypatch.setattr(local_api, "_resolve_share_redirect", lambda _url: PAGE + "?campaign=fixture-secret")
    monkeypatch.setattr("app.download_coordinator.active_vpn_tunnel", lambda: None)

    @contextmanager
    def open_desktop(*, start=False):
        store = SettingsStore(base_dir=tmp_path / "profile")
        controller = AppController(store)
        coordinator = DownloadCoordinator(controller, adapter=FakeAdapter())
        api = local_api.LocalApiServer(controller, coordinator, port=0, show_callback=Mock())
        bridge = Bridge(controller, Mock(), store, lambda: None, lambda: None, local_api_provider=lambda: api)
        try:
            assert api.origin_policy.authorize(ORIGIN)
            if start:
                api.start()
            yield bridge, api, coordinator
        finally:
            api.stop()
            bridge.close_postprocessing()
            controller.close()

    return open_desktop


@contextmanager
def extension(api):
    with socket.create_connection(api.address, timeout=4) as sock, sock.makefile("rb") as reader:
        assert b"101" in upgrade_extension_events(api, sock, reader, ORIGIN, api.token)[0]
        yield reader


def event(reader):
    op, length = reader.read(2)
    assert op == 0x81
    if length == 126:
        length = int.from_bytes(reader.read(2), "big")
    return json.loads(reader.read(length))


def post(api, request_id, suffix="", body=None):
    return call(api, "POST", f"/v1/desktop-downloads/{request_id}{suffix}", token=api.token,
                origin=ORIGIN, body=body or {})[:2]


@pytest.mark.parametrize("separator", ["\n", " ", "，", ",", ";", "|"])
def test_single_link_api_never_queues_only_the_first_url(desktop, separator):
    with desktop() as (bridge, _, _):
        response = bridge.download_from_url(BILI + separator + PAGE)
        assert response["ok"] is False and response["code"] == "multiple_urls"
        assert bridge.get_tasks() == []


def test_offline_link_is_visible_durable_and_local_transfer_uses_original_id(desktop):
    with desktop() as (bridge, api, coordinator):
        first = bridge.download_from_url(BILI + "&token=fixture-secret", "资料", False)
        assert first["ok"] and first["queued_for"] == "service"
        assert first["job"]["url"] == BILI
        assert bridge.download_from_url(BILI, "资料", False)["task_id"] == first["task_id"]
        assert len(bridge.get_tasks()) == 1
        assert coordinator.store.find_by_client_request_id(first["job"]["options"]["client_request_id"])
    with desktop(start=True) as (_, api, coordinator):
        done = wait_for(coordinator, first["job"]["id"], {"done", "failed"})
        assert done["status"] == "done"
        assert len(coordinator.adapter.rate_limits) == 1
        assert "fixture-secret" not in str(done)


def test_douyin_waits_for_browser_keeps_quality_and_accepts_one_claim_after_restart(desktop, monkeypatch):
    with desktop(start=True) as (bridge, api, coordinator):
        urls = [SHORT + "?token=fixture-secret"] * 6
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda url: bridge.download_from_url(url, "标题", False, "720p"), urls))
        assert len({r["task_id"] for r in results}) == 1
        first = results[0]
        assert first["queued_for"] == "extension"
        task = first["job"]["id"]
        assert coordinator.store.next_desktop_link()["url"] == SHORT
        assert bridge.get_tasks()[0]["error_details"]["code"] == "desktop_pending"
        assert not coordinator.store.expire_pending_batch("2100-01-01", {"code": "timed_out"})
        assert bridge.download_from_url(SHORT, "标题", True, "720p")["task_id"] == first["task_id"]
    transfers = []

    def download(url, directory, **options):
        transfers.append((url, options["quality"]))
        output = directory / "local.mp4"
        output.write_bytes(b"fixture-media" * 50)
        return output

    monkeypatch.setattr("app.download_coordinator.download_direct_media", download)
    with desktop(start=True) as (bridge, api, coordinator), extension(api) as reader:
        packet = event(reader)
        assert packet["type"] == "desktop-douyin-download" and packet["transcribe"] and packet["url"] == PAGE
        replay = coordinator.submit(SHORT, options={"client_request_id": first["job"]["options"]["client_request_id"],
                                                    "transcribe_after_download": False, "quality": "720p"})
        assert replay["id"] == task
        assert bridge.download_from_url(SHORT, "标题", True, "720p")["task_id"] == first["task_id"]
        rid = packet["request_id"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(lambda _: post(api, rid, "/claim")[0], range(2))) == [200, 404]
        status, data = post(api, rid, body={"media_url": MEDIA, "media_candidates": [MEDIA]})
        assert status == 202 and data["job"]["id"] == task
        assert post(api, rid, body={"media_url": MEDIA})[0] == 404
        done = wait_for(coordinator, task, {"queued", "failed"})
        assert done["status"] == "queued" and done["job_id"]
        assert transfers == [(MEDIA, "720p")]
        assert len(coordinator.store.list()) == len(api.controller.queue.list_jobs()) == 1
        assert not coordinator._transient_media_hints_for(task)
        assert "fixture-secret" not in str(done)


def test_cancellation_before_and_after_browser_claim_cannot_reenter(desktop):
    with desktop(start=True) as (bridge, api, coordinator):
        item = bridge.download_from_url(PAGE)["job"]
        bridge.cancel_tasks([f"dl:{item['id']}"])
        assert not coordinator.store.next_desktop_link()
        second = bridge.download_from_url(PAGE)
        with extension(api) as reader:
            rid = event(reader)["request_id"]
            assert post(api, rid, "/claim")[0] == 200
            bridge.cancel_tasks([second["task_id"]])
            assert post(api, rid, body={"media_url": MEDIA})[0] in (202, 404)
            assert all(job["status"] == "cancelled" for job in coordinator.store.list())
            assert not coordinator._transient_media_hints_for(second["job"]["id"])


def test_connection_loss_invalidates_claim_and_reconnect_continues_the_same_task(desktop):
    with desktop(start=True) as (bridge, api, coordinator):
        item = bridge.download_from_url(PAGE.replace("video/", "?modal_id=") + "&signature=fixture-secret")["job"]
        assert item["url"] == PAGE
        with extension(api) as reader:
            first = event(reader)["request_id"]
            assert post(api, first, "/claim")[0] == 200
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and first in api._desktop_download_requests:
            time.sleep(0.01)
        with extension(api) as reader:
            second = event(reader)["request_id"]
            assert second != first
            assert post(api, first, body={"media_url": MEDIA})[0] == 404
            assert post(api, second, "/claim")[0] == 200
            status, data = post(api, second, "/failure", {"code": "douyin_session_unavailable"})
            assert status == 202 and data["job"]["id"] == item["id"]
            assert data["job"]["status"] == "failed" and len(coordinator.store.list()) == 1
            assert "fixture-secret" not in str(coordinator.store.list())


def test_disabled_api_backup_and_temporary_media_never_queue(desktop):
    with desktop() as (bridge, api, coordinator):
        bridge._resource_guard = Mock()
        api.controller.settings["local_api_enabled"] = False
        assert bridge.download_from_url(PAGE)["code"] == "service_disabled"
        api.controller.settings["local_api_enabled"] = True
        api.controller._backup_restore_blocked = True
        assert bridge.download_from_url(PAGE)["code"] == "recovery_required"
        api.controller._backup_restore_blocked = False
        assert bridge.download_from_url(MEDIA)["code"] == "temporary_media_url"
        assert not coordinator.store.list()
        bridge._resource_guard.on_work_enqueued.assert_not_called()


def test_cross_variant_alias_survives_restart_without_rebinding_old_receipts(desktop):
    request = {"client_request_id": "audio-alias-0001", "transcribe_after_download": True, "quality": "audio-only"}
    with desktop() as (bridge, _, coordinator):
        original = bridge.download_from_url(PAGE, transcribe=False, quality="720p")["job"]
        assert coordinator.submit(PAGE, options=request)["id"] == original["id"]
    with desktop(start=True) as (_, api, coordinator):
        assert coordinator.submit(PAGE, options=request)["id"] == original["id"]
        replay = {"url": PAGE, "options": request}
        assert call(api, "POST", "/v1/downloads", origin=ORIGIN, token=api.token, body=replay)[0] == 202
        for quality in ("720p", "1080p"):
            with pytest.raises(DownloadAdapterError, match="提交凭据"):
                coordinator.submit(PAGE, options=dict(request, quality=quality))
        assert len(coordinator.store.list()) == 1


def test_stale_response_cannot_win_later_claim_and_rejected_sessions_are_cleared(desktop, monkeypatch):
    with desktop() as (bridge, api, coordinator):
        task = bridge.download_from_url(PAGE)["job"]["id"]
        for _ in range(2):
            coordinator.store.dispatch_desktop_link(task, PAGE)
        session = ({"name": "sessionid", "value": "fixture-secret"},)
        monkeypatch.setattr("app.download_coordinator.sanitize_douyin_session_cookies", lambda _: session)
        coordinator.submit(PAGE, desktop_task_id=task, desktop_attempt=1, session_cookies=[{}], media_url=MEDIA)
        assert session == ({},) and not coordinator._transient_media_hints_for(task)
        assert api._fail_desktop_link(task, "extension_error", "expired", 1)["status"] == "awaiting_browser"
        assert api._desktop_pending(task, 2)
        session[0].update(name="sessionid", value="fixture-secret")
        with pytest.raises(DownloadAdapterError, match="提交凭据"):
            coordinator.submit(PAGE, session_cookies=[{}], options={
                "client_request_id": coordinator.store.get(task)["options"]["client_request_id"],
                "quality": "1080p", "transcribe_after_download": True})
        assert session == ({},) and not coordinator._transient_sessions


def test_crash_after_cancellation_does_not_keep_a_permanently_unclaimable_task(desktop):
    with desktop() as (bridge, _, coordinator):
        task = bridge.download_from_url(BILI)["job"]["id"]
        assert coordinator.store.claim_next()["id"] == task
        assert coordinator.store.request_cancel(task)["cancel_requested"]
    with desktop(start=True) as (_, _, coordinator):
        assert coordinator.store.get(task)["status"] == "cancelled"
        assert not coordinator.adapter.rate_limits


def test_preflight_availability_and_deep_links_require_paired_origin(desktop, tmp_path):
    with desktop(start=True) as (bridge, api, coordinator):
        item = bridge.download_from_url(BILI, transcribe=True)["job"]
        waiting = wait_for(coordinator, item["id"], {"queued"})
        job_id = waiting["job_id"]
        root = api.controller.settings["output_dir"]
        raw = Path(root) / "document.txt"
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_text("fixture-private-document", encoding="utf8")
        queue = api.controller.queue
        with queue._lock, queue._conn:
            queue._conn.execute("UPDATE jobs SET status='done', raw_path=? WHERE id=?", (str(raw), job_id))
        status, result, _ = call(api, "GET", "/v1/downloads?url=" + BILI, token=api.token, origin=ORIGIN)
        assert status == 200 and result["download_quality"] == "best-available"
        assert result["jobs"][0]["saved_available"] and result["jobs"][0]["document_available"]
        assert "fixture-private-document" not in str(result) and str(tmp_path) not in str(result)
        row = coordinator.store.get(item["id"])
        row = coordinator.store.transition(item["id"], row["status"], downloaded_path=None)
        assert local_api._preflight_job(api.controller, row)["saved_available"]
        source = tmp_path / "audio.m4a"
        source.write_bytes(b"fixture-audio")
        with queue._lock, queue._conn:
            queue._conn.execute("UPDATE jobs SET source_path=?, raw_path=NULL WHERE id=?", (str(source), job_id))
        check = local_api._preflight_job(api.controller, row)
        assert not check["saved_available"] and not check["document_available"]
        row["options"].update(quality="audio-only", audio_only=True)
        assert local_api._preflight_job(api.controller, row)["saved_available"]
        for target in (f"document:{job_id}", f"download:{item['id']}"):
            body = {"page": target}
            for origin, token in [(ORIGIN, ""), (OTHER_ORIGIN, api.token), ("", api.token)]:
                assert call(api, "POST", "/v1/show", origin=origin, token=token, body=body)[0] in (401, 403)
            assert call(api, "POST", "/v1/show", origin=ORIGIN, token=api.token, body=body)[0] == 200
            api.show_callback.assert_called_once_with(target)
            api.show_callback.reset_mock()
        assert call(api, "POST", "/v1/show", origin=ORIGIN, token=api.token,
                    body={"page": "document:broken"})[0] == 400
        api.show_callback.assert_not_called()
