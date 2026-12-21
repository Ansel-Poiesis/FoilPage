# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Regression tests for DocumentIndex LRU, Bridge O(1) lookups/pushes, coordinator & local API perf."""
from __future__ import annotations

import http.client
import io
import json
import os
import socket
import sys
import threading
import time
import urllib.request
from collections import OrderedDict
from pathlib import Path
from unittest import mock

import pytest

from app import bridge as bridge_mod
from app import document_search
from app import local_api
from app.bridge import Bridge
from app.controller import AppController
from app.document_search import DocumentIndex, _Text
from app.download_coordinator import DownloadCoordinator
from app.local_api import LocalApiServer, _LoopbackHttpServer
from engine.settings import SettingsStore
from test_agent_control import completed


class _RecordingWindow:
    def __init__(self) -> None:
        self.scripts: list[str] = []

    def evaluate_js(self, script: str) -> None:
        self.scripts.append(script)


class _DummyWorker:
    running = False
    pid = None


def _make_app(tmp_path: Path):
    store = SettingsStore(base_dir=tmp_path / "data")
    controller = AppController(store)
    window = _RecordingWindow()
    bridge = Bridge(
        controller, _DummyWorker(), store,
        window_provider=lambda: window,
        on_quit=lambda: None,
    )
    return controller, bridge, window, store


# ------------------------------------------------------------------ DocumentIndex LRU & memory
def test_document_index_true_lru_eviction_and_clear(tmp_path: Path, monkeypatch) -> None:
    controller, _, _, _ = _make_app(tmp_path)
    try:
        t1, f1, _ = completed(controller, "111111111111", text="第一篇**Markdown**正文 " + "甲" * 1200)
        t2, f2, _ = completed(controller, "222222222222", text="第二篇**Markdown**正文 " + "乙" * 1200)
        t3, f3, _ = completed(controller, "333333333333", text="第三篇**Markdown**正文 " + "丙" * 1200)
        root = str(controller.settings["output_dir"])
        rows = {row["task_id"]: row for row in controller.task_rows(include_archived=True)}

        sample_cost = _Text.build((1, 1, 1, 1, 1), f1.read_text(encoding="utf-8")).cost
        budget = sample_cost * 2 + 512
        monkeypatch.setattr(document_search, "INDEX_BYTES", budget)

        index = DocumentIndex()
        assert isinstance(index.files, OrderedDict)
        live: set = set()
        assert index._read(rows[t1[4:]], str(f1), root, live) is not None
        assert index._read(rows[t2[4:]], str(f2), root, live) is not None
        assert len(index.files) == 2
        assert index.cost <= budget

        # Touch t1 so t1 becomes MRU and t2 becomes LRU.
        assert index._read(rows[t1[4:]], str(f1), root, live) is not None
        assert [key[0] for key in index.files] == [t2[4:], t1[4:]]

        # Inserting t3 must evict LRU (t2) while retaining MRU (t1) and caching t3.
        assert index._read(rows[t3[4:]], str(f3), root, live) is not None
        assert [key[0] for key in index.files] == [t1[4:], t3[4:]]
        assert 0 < index.cost <= budget

        # clear() must drop all entries, cost and pagination state cleanly.
        index.page_key = ("token", "needle")
        index.results = [{"task_id": t1}]
        index.expires = time.monotonic() + 10
        index.clear()
        assert len(index.files) == 0
        assert index.cost == 0
        assert index.page_key is None
        assert index.stamps == {}
        assert index.results == []
        assert index.expires == 0
    finally:
        controller.close()


def test_document_search_text_compacts_memory_without_altering_offsets() -> None:
    source = "😀开头\r\n" + ("这是带有**重点**与 FoILPage 的重复段落。\n" * 200) + "尾部**关键词**与 Straße"
    legacy_three_copies = (
        sys.getsizeof(source)
        + sys.getsizeof(source.replace("**", ""))
        + sys.getsizeof(source.replace("**", "").casefold())
        + 1024
    )
    entry = _Text.build((len(source.encode("utf-8")), 1, 1, 1, 1), source)
    assert entry.cost < legacy_three_copies * 0.65

    needle = "strasse"
    hits = list(entry.hits(needle, document_search._signature(needle)))
    assert len(hits) == 1
    sliced = source.encode("utf-16-le")[hits[0]["start"] * 2:hits[0]["end"] * 2].decode("utf-16-le")
    assert sliced == "Straße"

    # Miss path must not decompress or materialize source.
    with mock.patch.object(_Text, "_materialize", side_effect=AssertionError("miss materialized source")):
        assert list(entry.hits("绝不存在词", document_search._signature("绝不存在词"))) == []


# ------------------------------------------------------------------ _bundled_extension_revision scandir cache
def test_bundled_extension_revision_avoids_rglob_and_reuses_signature_without_rereading(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "browser-extension"
    root.mkdir()
    target = root / "background.js"
    target.write_text("console.log('v1');", encoding="utf-8")

    now = [1000.0]
    monkeypatch.setattr(local_api, "_extension_dir", lambda: root)
    monkeypatch.setattr(local_api.time, "time", lambda: now[0])
    monkeypatch.setitem(local_api._EXTENSION_REVISION_CACHE, "root", None)
    monkeypatch.setitem(local_api._EXTENSION_REVISION_CACHE, "revision", "")
    monkeypatch.setitem(local_api._EXTENSION_REVISION_CACHE, "signature", None)
    monkeypatch.setitem(local_api._EXTENSION_REVISION_CACHE, "at", 0.0)

    with mock.patch.object(Path, "rglob", side_effect=AssertionError("slow Path.rglob should not be used")):
        first = local_api._bundled_extension_revision()
    assert len(first) == 16

    # Unchanged directory: even well past 30s, never calls rglob or read_bytes.
    for ts in (1015.0, 1035.0, 1500.0):
        now[0] = ts
        with mock.patch.object(Path, "rglob", side_effect=AssertionError("rglob called")), \
             mock.patch.object(Path, "read_bytes", side_effect=AssertionError("read_bytes called on unchanged sig")):
            assert local_api._bundled_extension_revision() == first

    # Immediate hot-fix edit (even within 1ms) is detected immediately.
    target.write_text("console.log('v2-changed');", encoding="utf-8")
    st = target.stat()
    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
    second = local_api._bundled_extension_revision()
    assert len(second) == 16 and second != first


# ------------------------------------------------------------------ _probe_vpn_state & coordinator
def test_probe_vpn_state_skips_powershell_probe_without_recent_vpn_failures(tmp_path: Path, monkeypatch) -> None:
    controller, _, _, _ = _make_app(tmp_path)
    try:
        coordinator = DownloadCoordinator(controller, adapter=mock.Mock())
        tunnel_calls = 0

        def fake_tunnel() -> str:
            nonlocal tunnel_calls
            tunnel_calls += 1
            return ""

        monkeypatch.setattr("app.download_coordinator.active_vpn_tunnel", fake_tunnel)

        # No failed rows -> active_vpn_tunnel must NEVER be invoked.
        coordinator._vpn_probe_at = 0.0
        coordinator._probe_vpn_state()
        assert tunnel_calls == 0

        # Non-VPN failure -> active_vpn_tunnel still must NOT be invoked.
        non_vpn = controller.downloads.create(
            "https://www.bilibili.com/video/BV1novpn", "普通失败", "bilibili",
            {"transcribe_after_download": False},
        )
        controller.downloads.transition(non_vpn["id"], "resolving")
        controller.downloads.transition(
            non_vpn["id"], "failed",
            error={"code": "network_error", "message": "timeout", "retryable": True},
        )
        coordinator._vpn_probe_at = 0.0
        coordinator._probe_vpn_state()
        assert tunnel_calls == 0

        # Recent VPN-blocked failure -> active_vpn_tunnel IS invoked and auto-retries task.
        vpn_row = controller.downloads.create(
            "https://www.bilibili.com/video/BV1vpnfail", "VPN失败", "bilibili",
            {"transcribe_after_download": False},
        )
        controller.downloads.transition(vpn_row["id"], "resolving")
        controller.downloads.transition(
            vpn_row["id"], "failed",
            error={
                "code": "source_rate_limited",
                "message": "412",
                "retryable": True,
                "diagnostic": {"vpn_tunnel": "WindscribeWireguard", "phase": "download_failure"},
            },
        )
        coordinator._vpn_probe_at = 0.0
        coordinator._probe_vpn_state()
        assert tunnel_calls == 1
        refreshed = controller.downloads.get(vpn_row["id"])
        assert refreshed is not None and refreshed["status"] == "received"
        assert refreshed["options"].get("vpn_auto_retries") == 1

        # Exhausted vpn_auto_retries >= 3 must NOT invoke active_vpn_tunnel.
        controller.downloads.transition(vpn_row["id"], "resolving")
        controller.downloads.transition(
            vpn_row["id"], "failed",
            options={**refreshed["options"], "vpn_auto_retries": 3},
            error={
                "code": "source_rate_limited",
                "message": "412",
                "retryable": True,
                "diagnostic": {"vpn_tunnel": "WindscribeWireguard"},
            },
        )
        coordinator._vpn_probe_at = 0.0
        coordinator._probe_vpn_state()
        assert tunnel_calls == 1, "exhausted vpn_auto_retries >= 3 should skip VPN probe"
    finally:
        controller.close()


def test_coordinator_list_batches_linked_job_lookups(tmp_path: Path, monkeypatch) -> None:
    controller, _, _, _ = _make_app(tmp_path)
    try:
        coordinator = DownloadCoordinator(controller, adapter=mock.Mock())
        for idx in range(5):
            media_file = tmp_path / f"clip_{idx}.mp4"
            media_file.write_bytes(f"media-{idx}".encode("utf-8"))
            imported = controller.import_files([str(media_file)])[0].item
            job_id = controller.enqueue_media([imported["id"]]).created[0]
            dl = controller.downloads.create(
                f"https://www.bilibili.com/video/BV1batch{idx}", f"视频{idx}", "bilibili",
                {"transcribe_after_download": True},
            )
            controller.downloads.transition(dl["id"], "resolving")
            controller.downloads.transition(dl["id"], "downloading")
            controller.downloads.transition(dl["id"], "imported", downloaded_path=str(media_file), media_id=imported["id"])
            controller.downloads.transition(dl["id"], "queued", job_id=job_id)

        monkeypatch.setattr(
            controller.queue, "get_job",
            lambda _jid: pytest.fail("list() fell back to per-row queue.get_job N+1"),
        )
        rows = coordinator.list(limit=50)
        assert len(rows) == 5
    finally:
        controller.close()


def test_copy_browser_output_is_atomic_on_interruption(tmp_path: Path, monkeypatch) -> None:
    controller, _, _, _ = _make_app(tmp_path)
    try:
        coordinator = DownloadCoordinator(controller, adapter=mock.Mock())
        src = tmp_path / "chrome.mp4"
        src.write_bytes(b"complete-video-payload")
        dl = controller.downloads.create(
            "https://www.douyin.com/video/123456789012", "视频", "douyin",
            {
                "mode": "browser",
                "transcribe_after_download": False,
                "managed_download_root": str(tmp_path / "managed"),
            },
        )
        monkeypatch.setattr("app.download_coordinator.prepare_download_output", lambda s, *_a, **_kw: s)

        def failing_copy(_src, dst, length=0):
            dst.write(b"partial")
            raise OSError("disk interrupted")

        monkeypatch.setattr("app.download_coordinator.shutil.copyfileobj", failing_copy)
        with pytest.raises(OSError, match="disk interrupted"):
            coordinator._copy_browser_output(dl, src)

        managed_dir = tmp_path / "managed"
        assert list(managed_dir.iterdir()) == [], "interrupted copy must leave neither partial target nor .part file"
    finally:
        controller.close()


# ------------------------------------------------------------------ _push_state O(1) short-circuit
def test_push_state_short_circuits_without_serialization_when_unchanged(tmp_path: Path, monkeypatch) -> None:
    controller, bridge, window, _ = _make_app(tmp_path)
    try:
        # First push builds payload and delivers once.
        bridge.push_state()
        assert len(window.scripts) == 1

        # Second unchanged push must skip task_rows, json.dumps, sha256 and evaluate_js.
        with mock.patch.object(controller, "task_rows", side_effect=AssertionError("task_rows called on idle push")), \
             mock.patch.object(bridge_mod.json, "dumps", side_effect=AssertionError("json.dumps called on idle push")), \
             mock.patch.object(bridge_mod.hashlib, "sha256", side_effect=AssertionError("sha256 called on idle push")):
            bridge.push_state()
        assert len(window.scripts) == 1

        # Setting change immediately invalidates fast key and triggers a push.
        controller.save_settings({"theme": "paper"})
        bridge.push_state()
        assert len(window.scripts) == 2

        # Pending notification bypasses fast key and delivers.
        bridge.push_state(notifications=[{"title": "提示", "message": "ok"}])
        assert len(window.scripts) == 3

        # Next idle push short-circuits again.
        with mock.patch.object(bridge_mod.json, "dumps", side_effect=AssertionError("json.dumps called after delivery")):
            bridge.push_state()
        assert len(window.scripts) == 3
    finally:
        controller.close()


# ------------------------------------------------------------------ get_reader / export_subtitles O(1) & streaming
def test_get_reader_and_export_subtitles_avoid_full_task_rows_scan(tmp_path: Path) -> None:
    controller, bridge, _, _ = _make_app(tmp_path)
    try:
        task_id, final_path, raw_path = completed(controller, "abcdef012345", text="单篇点查正文")
        seg_path = raw_path.with_name(raw_path.stem.removesuffix("_raw") + "_segments.json")
        seg_path.write_text(json.dumps([{"start": 0.0, "end": 1.5, "text": "第一句"}]), encoding="utf-8")

        with mock.patch.object(controller, "task_rows", side_effect=AssertionError("full task_rows scan triggered")):
            reader = bridge.get_reader(task_id, "final")
            assert reader["ok"] is True
            assert reader["text"] == "单篇点查正文"
            assert reader["revision"]

            srt_dest = tmp_path / "exported.srt"
            sub = bridge.export_subtitles(task_id, "srt", str(srt_dest))
            assert sub["ok"] is True
            assert srt_dest.is_file()
            assert "第一句" in srt_dest.read_text(encoding="utf-8-sig")
    finally:
        controller.close()


def test_get_reader_streams_large_file_without_full_read_bytes(tmp_path: Path) -> None:
    controller, bridge, _, _ = _make_app(tmp_path)
    try:
        oversized = "字" * 666_666 + "尾" + ("超长内容" * 50_000)
        task_id, final_path, _ = completed(controller, "fedcba987654", text=oversized)
        total_size = final_path.stat().st_size
        assert total_size > 2_100_000

        with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("full read_bytes used")):
            res = bridge.get_reader(task_id, "final", full=False)
        assert res["ok"] is True
        assert res["truncated"] is True
        assert res["revision"] is None
        assert res["size"] == total_size
        assert res["text"] == "字" * 666_666
    finally:
        controller.close()


def test_sync_product_notifications_throttles_before_notice_context(tmp_path: Path) -> None:
    controller, bridge, _, _ = _make_app(tmp_path)
    try:
        controller.save_settings({"subscription_server_url": "https://pay.example.invalid"})
        bridge._product_sync_at = time.monotonic()
        with mock.patch.object(bridge, "_notice_context", side_effect=AssertionError("_notice_context called while throttled")):
            bridge.sync_product_notifications_in_background()
    finally:
        controller.close()


def test_import_files_batches_enqueue_media_in_single_call(tmp_path: Path) -> None:
    controller, bridge, _, _ = _make_app(tmp_path)
    try:
        paths = []
        for idx in range(3):
            p = tmp_path / f"audio_{idx}.wav"
            p.write_bytes(f"RIFF-payload-{idx}".encode("utf-8"))
            paths.append(str(p))

        with mock.patch.object(controller, "enqueue_media", wraps=controller.enqueue_media) as enqueue_spy:
            result = bridge.import_files(paths)

        assert result["ok"] is True
        assert result["imported"] == 3
        assert len(result["enqueued"]) == 3
        assert enqueue_spy.call_count == 1
        assert len(enqueue_spy.call_args.args[0]) == 3
    finally:
        controller.close()


def test_get_documents_does_not_read_legacy_distill_body_from_disk(tmp_path: Path) -> None:
    controller, bridge, _, _ = _make_app(tmp_path)
    try:
        task_id, final_path, _ = completed(controller, "123456abcdef", text="正文")
        distill_file = final_path.with_name("legacy_distill.md")
        distill_file.write_text("# 精简稿\n\n内容", encoding="utf-8")
        manifest = controller.queue.get_manifest(task_id[4:])
        manifest.update(distill_status="done", distill_path=str(distill_file))
        manifest.pop("distill_versions", None)
        manifest.pop("distill_actual_chars", None)
        controller.queue.replace_manifest(manifest)

        with mock.patch.object(Path, "read_text", side_effect=AssertionError("get_documents read file text")):
            docs = bridge.get_documents("", "全部")
        assert len(docs) == 1
        assert docs[0]["has_distill"] is True
        assert docs[0]["distill_count"] == 1
    finally:
        controller.close()


def test_postprocess_threads_prune_dead_and_logout_closes_response(tmp_path: Path, monkeypatch) -> None:
    controller, bridge, _, _ = _make_app(tmp_path)
    try:
        dead = threading.Thread(target=lambda: None, daemon=True)
        dead.start()
        dead.join(timeout=2)
        assert not dead.is_alive()

        alive_gate = threading.Event()
        alive = threading.Thread(target=lambda: alive_gate.wait(5), daemon=True)
        alive.start()
        try:
            bridge._postprocess_threads.append(dead)
            bridge._register_postprocess_thread(alive)
            assert dead not in bridge._postprocess_threads
            assert alive in bridge._postprocess_threads
        finally:
            alive_gate.set()
            alive.join(timeout=2)

        # Verify account_logout uses context manager so HTTP response is closed.
        closed = []

        class _TrackedResponse(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                closed.append(True)
                self.close()

        controller.save_settings({
            "subscription_server_url": "https://pay.example.invalid",
            "account_login_token": "tok-123",
        })
        monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=10: _TrackedResponse(b'{"ok":true}'))
        res = bridge.account_logout()
        assert res == {"ok": True}
        assert closed == [True]
    finally:
        controller.close()


# ------------------------------------------------------------------ LocalApiServer _body & poll_interval
def test_local_api_rejects_chunked_transfer_encoding_and_uses_tuned_poll_interval(tmp_path: Path) -> None:
    import inspect

    sig = inspect.signature(_LoopbackHttpServer.serve_forever)
    assert sig.parameters["poll_interval"].default >= 1.0

    controller, _, _, _ = _make_app(tmp_path)
    coordinator = mock.Mock()
    coordinator.start = mock.Mock()
    coordinator.stop = mock.Mock()
    server = LocalApiServer(controller, coordinator, port=0)
    server.start()
    token = controller.settings["local_api_token"]
    try:
        host, port = server.address
        raw_req = (
            "POST /v1/downloads HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Authorization: Bearer {token}\r\n"
            "Content-Type: application/json\r\n"
            "Transfer-Encoding: chunked\r\n"
            "\r\n"
            "2\r\n{}\r\n0\r\n\r\n"
        ).encode("ascii")
        with socket.create_connection((host, port), timeout=3) as sock:
            sock.sendall(raw_req)
            resp = b""
            while b"\r\n\r\n" not in resp:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                resp += chunk
            head, _, tail = resp.partition(b"\r\n\r\n")
            assert b"400" in head.splitlines()[0]
            while True:
                more = sock.recv(4096)
                if not more:
                    break
                tail += more
        payload = json.loads(tail.decode("utf-8"))
        assert payload["error"]["code"] == "invalid_request"

        # Normal Content-Length request still succeeds cleanly.
        conn = http.client.HTTPConnection(host, port, timeout=3)
        conn.request("GET", "/health")
        health_resp = conn.getresponse()
        assert health_resp.status == 200
        conn.close()
    finally:
        server.stop()
        controller.close()


# ------------------------------------------------------------------ Round 3 Deadlock & Cache Regressions
def test_concurrent_slim_storage_and_document_search_never_deadlock(tmp_path: Path) -> None:
    """P0-2: DocumentIndex.search() and slim_storage() must never AB-BA deadlock."""
    from engine.storage_slimmer import slim_storage

    controller, _, _, _ = _make_app(tmp_path)
    try:
        completed(controller, "111122223333", text="这是一个包含检索目标词的文稿正文")
        index = DocumentIndex()
        controller._document_index = index

        # First verify in isolation that slim_storage calls reclaim_memory AFTER
        # releasing controller.media_action_lock.
        lock_released_on_reclaim: list[bool] = []
        orig_reclaim = controller.reclaim_memory

        def tracked_reclaim():
            box: list[bool] = []

            def _probe():
                got = controller.media_action_lock.acquire(blocking=False)
                if got:
                    controller.media_action_lock.release()
                box.append(got)

            t = threading.Thread(target=_probe)
            t.start()
            t.join(timeout=2.0)
            lock_released_on_reclaim.append(bool(box and box[0]))
            return orig_reclaim()

        controller.reclaim_memory = tracked_reclaim
        slim_storage(controller, {"vacuum_database": True})
        assert lock_released_on_reclaim == [True], "slim_storage must release media_action_lock before reclaim_memory"

        # Now stress concurrent slim_storage + DocumentIndex.search across two threads.
        controller.reclaim_memory = orig_reclaim
        errors: list[Exception] = []
        stop = threading.Event()

        def _slim_loop():
            try:
                for _ in range(8):
                    slim_storage(controller, {"vacuum_database": True})
            except Exception as exc:
                errors.append(exc)
            finally:
                stop.set()

        def _search_loop():
            try:
                while not stop.is_set():
                    hits = index.search(controller, "检索目标词")
                    assert len(hits) == 1
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=_slim_loop, daemon=True)
        t2 = threading.Thread(target=_search_loop, daemon=True)
        t1.start()
        t2.start()
        t1.join(timeout=15.0)
        t2.join(timeout=15.0)
        assert not t1.is_alive() and not t2.is_alive(), "AB-BA deadlock between slim_storage and DocumentIndex.search!"
        assert errors == []
    finally:
        controller.close()


def test_is_document_busy_for_deletion_never_acquires_bridge_lock(tmp_path: Path) -> None:
    """P0-3: is_document_busy_for_deletion must work without taking bridge._lock."""
    controller, bridge, _, _ = _make_app(tmp_path)
    try:
        bridge._verify = {"running": True, "task_id": "abc123456789"}
        bridge._distill = {"running": False, "task_id": ""}
        bridge._translation = {"running": False, "task_id": ""}
        bridge._batch_agent = {"running": False}

        # Hold bridge._lock on the main thread and verify another thread holding
        # controller.media_action_lock can call is_document_busy_for_deletion immediately!
        results: list[tuple[bool, bool]] = []
        errors: list[Exception] = []

        def _check_while_bridge_locked():
            try:
                with controller.media_action_lock:
                    busy_hit = bridge.is_document_busy_for_deletion("job:abc123456789")
                    idle_hit = bridge.is_document_busy_for_deletion("job:999999999999")
                    results.append((busy_hit, idle_hit))
            except Exception as exc:
                errors.append(exc)

        with bridge._lock:
            t = threading.Thread(target=_check_while_bridge_locked, daemon=True)
            t.start()
            t.join(timeout=2.0)
            assert not t.is_alive(), "is_document_busy_for_deletion blocked on bridge._lock!"
        assert errors == []
        assert results == [(True, False)]
    finally:
        controller.close()


def test_slim_storage_and_auto_cleanup_invalidate_push_fast_key_and_digest(tmp_path: Path) -> None:
    """P2-5: slim_storage and run_auto_cleanup_now must clear _last_push_fast_key & _last_push_digest."""
    controller, bridge, window, _ = _make_app(tmp_path)
    try:
        bridge.push_state()
        assert bridge._last_push_fast_key is not None
        assert bridge._last_push_digest is not None

        res = bridge.slim_storage({"clean_temp_and_logs": True})
        assert res["ok"] is True
        assert bridge._last_push_fast_key is None
        assert bridge._last_push_digest is None

        bridge.push_state()
        assert bridge._last_push_fast_key is not None
        assert bridge._last_push_digest is not None

        auto_res = bridge.run_auto_cleanup_now()
        assert auto_res["ok"] is True
        assert bridge._last_push_fast_key is None
        assert bridge._last_push_digest is None
        assert len(window.scripts) >= 1
    finally:
        controller.close()
