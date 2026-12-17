# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Explicit desktop retry owns one task, even across browser/process restarts."""
import hashlib
import json
import socket
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from app.bridge import Bridge
from app.controller import AppController
from app.download_coordinator import DownloadCoordinator, douyin_recovery_video
from app.local_api import LocalApiServer
from engine.download_store import DownloadStateError
from engine.settings import SettingsStore
from test_download_fallback_iteration import FIRST, SECOND, PLAY, PAGE, failed_direct
from test_local_api import ORIGIN, call, upgrade_extension_events


VIDEO = PAGE.rsplit("/", 1)[1]


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    store = SettingsStore(base_dir=tmp_path / "data")
    controller = AppController(store)
    coordinator = DownloadCoordinator(controller)
    api = LocalApiServer(controller, coordinator, port=0)
    bridge = Bridge(controller, Mock(), store, lambda: None, lambda: None, local_api_provider=lambda: api)
    monkeypatch.setattr(api.client_config, "start", lambda: None)
    # Manually tick the real worker to make response/cancel order deterministic.
    monkeypatch.setattr(coordinator, "start", coordinator._stop.clear)
    api.start()
    try:
        assert api.origin_policy.authorize(ORIGIN)
        yield bridge, api, coordinator
    finally:
        api.stop()
        controller.close()


def failed(coordinator, *, transcribe=True, page=PAGE, receipt="fixture-retry-original"):
    job = coordinator.submit(page, options={
        "transcribe_after_download": transcribe, "client_request_id": receipt,
        "quality": "best-available", "browser_fallback": True,
    })
    row = coordinator.store.transition(job["id"], "resolving")
    coordinator.store.transition(row["id"], "failed", error={
        "code": "douyin_verification_required", "retryable": False,
    }, options={**row["options"], "mode": "browser", "browser_attempted": [
        hashlib.sha256(FIRST.encode()).hexdigest()
    ]})
    return row["id"]


def request(api, item, action, video=VIDEO, **fields):
    body = {"action": action, "recovery_id": item["error"]["diagnostic"]["recovery_id"],
            "video_id": video, **fields}
    status, data, _ = call(api, "POST", f"/v1/downloads/{item['id']}/recover",
                           origin=ORIGIN, token=api.token, body=body)
    return status, data


def read_event(api):
    with socket.create_connection(api.address, timeout=3) as client, client.makefile("rb") as reader:
        assert b"101" in upgrade_extension_events(api, client, reader, ORIGIN, api.token)[0]
        opcode, length = reader.read(2)
        assert opcode == 0x81 and length < 126
        return json.loads(reader.read(length))


@pytest.mark.parametrize("transcribe", [True, False])
def test_reconnect_original_task_claim_once_then_complete_locally(desktop, monkeypatch, transcribe):
    bridge, api, coordinator = desktop
    task = failed(coordinator, transcribe=transcribe)
    historic = failed(coordinator, page=PAGE + "1", receipt="fixture-other-original")
    result = bridge.retry_downloads([f"dl:{task}", f"dl:{task}"])
    assert result["retried"] == [f"dl:{task}"] and not result["needs_page"]
    row = next(t for t in bridge.get_tasks() if t["task_id"] == f"dl:{task}")
    assert row["status"] == "awaiting_browser" and not row["error"]
    assert row["error_details"]["diagnostic"]["recovery_stage"] == "capture"
    assert read_event(api) == {"type": "douyin-recovery", "task_id": task}
    item = coordinator.get(task)
    api.stop()
    api.start()
    assert read_event(api) == {"type": "douyin-recovery", "task_id": task}
    assert coordinator.get(historic)["status"] == "failed"
    assert request(api, item, "claim", video="1111111111111111")[1]["accepted"] is False
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: request(api, item, "claim")[1], range(4)))
    assert sum(r["accepted"] for r in results) == 1
    active = coordinator.get(task)
    assert active["error"]["diagnostic"]["recovery_stage"] == "verify"
    assert request(api, item, "resume", media_candidates=[SECOND])[1]["accepted"] is False
    for invalid in ([FIRST], [PLAY], [], [SECOND] * 9, ["https://example.invalid/media.mp4"]):
        assert request(api, active, "resume", media_candidates=invalid)[0] == 400
    assert request(api, active, "resume", browser_session=[], media_candidates=[SECOND])[0] == 400
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: request(api, active, "resume", media_candidates=[FIRST, SECOND])[1], range(4)))
    assert sum(r["accepted"] for r in results) == 1
    assert "signature=" not in json.dumps(results)
    assert len(coordinator.store.list()) == 2
    assert coordinator.store.find_by_client_request_id("fixture-retry-original")["id"] == task
    assert coordinator._transient_media_hints_for(task) == (SECOND,)
    transfers = []

    def download(url, directory, **kwargs):
        assert not kwargs["session_cookies"]
        transfers.append(url)
        path = directory / "fixture.mp4"
        path.write_bytes(b"fixture" * 100)
        return path

    monkeypatch.setattr("app.download_coordinator.download_direct_media", download)
    # A late Chrome callback cannot create an unrelated import/ASR job while
    # the recovered local transfer owns this row.
    assert coordinator.submit_local_file("late.mp4", download_id=task)["media_id"] is None
    assert not api.controller.queue.list_jobs()
    coordinator._run_one(coordinator.store.claim_next())
    done = coordinator.get(task)
    assert transfers == [SECOND] and done["status"] == ("queued" if transcribe else "done")
    assert done["options"]["transcribe_after_download"] == transcribe
    assert done["options"]["quality"] == "best-available"
    assert len(api.controller.queue.list_jobs()) == int(transcribe)
    assert not coordinator._transient_media_hints_for(task)
    assert request(api, active, "resume", media_candidates=[SECOND])[1]["accepted"] is False


def test_cancel_and_expired_callbacks_never_resurrect_download(desktop):
    bridge, api, coordinator = desktop
    task = failed(coordinator)
    old = api.request_douyin_recovery(task)
    assert api.request_douyin_recovery(task) == old
    waiting = request(api, old, "claim")[1]["job"]
    assert coordinator.store.expire_pending_batch("2100-01-01", {"code": "download_pending_timeout"}) == [task]
    renewed = api.request_douyin_recovery(task)
    assert request(api, waiting, "resume", media_candidates=[SECOND])[1]["accepted"] is False
    active = request(api, renewed, "claim")[1]["job"]
    assert bridge.cancel_tasks([f"dl:{task}"])["ok"]
    assert request(api, active, "resume", media_candidates=[SECOND])[1]["accepted"] is False
    assert coordinator.get(task)["status"] == "cancelled"
    assert not coordinator._transient_media_hints_for(task)
    assert coordinator.store.claim_next() is None
    with pytest.raises(DownloadStateError):
        api.request_douyin_recovery(task)


def test_only_explicit_verify_opens_paired_browser_and_cancel_discards_queued_hints(desktop):
    bridge, api, coordinator = desktop
    task = failed(coordinator)
    pending = api.request_douyin_recovery(task)
    claimed = request(api, pending, "claim")[1]["job"]
    assert not bridge.open_video_page(f"dl:{task}")["ok"]
    with socket.create_connection(api.address, timeout=3) as client, client.makefile("rb") as reader:
        assert b"101" in upgrade_extension_events(api, client, reader, ORIGIN, api.token)[0]
        assert json.loads(reader.read(reader.read(2)[1]))["type"] == "douyin-recovery"
        assert bridge.open_video_page(f"dl:{task}") == {"ok": True}
        assert json.loads(reader.read(reader.read(2)[1])) == {"type": "open-douyin-recovery", "task_id": task}
    assert request(api, claimed, "resume", media_candidates=[SECOND])[1]["accepted"]
    assert bridge.cancel_tasks([f"dl:{task}"])["ok"]
    assert not coordinator._transient_media_hints_for(task)
    assert coordinator.store.claim_next() is None


def test_lost_ephemeral_address_rearms_passively_rejected_transfer_stops(desktop, monkeypatch):
    bridge, api, coordinator = desktop
    task = failed(coordinator)
    pending = api.request_douyin_recovery(task)
    claimed = request(api, pending, "claim")[1]["job"]
    assert request(api, claimed, "resume", media_candidates=[SECOND])[1]["accepted"]
    coordinator._clear_transient_data()
    coordinator._run_one(coordinator.store.claim_next())
    waiting = coordinator.get(task)
    assert waiting["error"]["diagnostic"]["recovery_stage"] == "verify"
    assert request(api, waiting, "resume", media_candidates=[SECOND])[1]["accepted"]
    monkeypatch.setattr("app.download_coordinator.download_direct_media", failed_direct)
    coordinator._run_one(coordinator.store.claim_next())
    verify = coordinator.get(task)
    assert verify["error"]["diagnostic"]["recovery_stage"] == "verify"
    assert request(api, verify, "resume", media_candidates=[SECOND])[0] == 400
    assert request(api, verify, "resume", media_candidates=[SECOND.replace("two", "new")])[1]["accepted"]
    coordinator._run_one(coordinator.store.claim_next())
    assert coordinator.get(task)["status"] == "failed"
    assert coordinator.store.claim_next() is None
    assert not request(api, waiting, "resume", media_candidates=[SECOND])[1]["accepted"]
    assert len(coordinator.store.list()) == 1


def test_do_not_retry_gallery_other_hosts_or_conflict_with_new_live_task(desktop):
    bridge, api, coordinator = desktop
    task = failed(coordinator)
    row = coordinator.get(task)
    for url in (PAGE.replace("/video/", "/note/"), PAGE.replace("douyin.com", "douyin.com.other.invalid"),
                PAGE.replace("www.douyin", "notdouyin"), SECOND):
        assert not douyin_recovery_video({**row, "url": url})
    assert not douyin_recovery_video({**row, "downloaded_path": "already.mp4"})
    other = coordinator.submit(PAGE, options={"transcribe_after_download": False})
    result = bridge.retry_downloads([f"dl:{task}"])
    assert result["skipped"] == 1 and not result["retried"]
    assert coordinator.get(other["id"])["status"] == "received"
    assert coordinator.get(task)["status"] == "failed"
